#!/usr/bin/env python3
"""Shared Claude CLI plumbing, extracted from security_audit.py so a second tool
(query_baseline.py) does not duplicate ~150 lines of proven, tested infrastructure.

Every call runs through the local `claude` CLI against the Claude Code subscription;
API keys are stripped from the child environment so a stray ANTHROPIC_API_KEY can never
turn this into per-token billing. Nothing here is security-audit-specific — callers own
their own prompts, cache directory and prompt-version constant.
"""

import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

# Headless CLI calls include Node/model startup overhead on top of the actual generation.
CLAUDE_TIMEOUT = 900

PROVIDERS = ('claude', 'gemini')
PROVIDER_LABELS = {'claude': 'Claude', 'gemini': 'Gemini'}
DEFAULT_MODELS = {
    'claude': ('claude-opus-5-5', 'claude-opus-5-5'),
    'gemini': ('gemini-4-neon-high', 'gemini-4-carbon-high'),
}

_active_provider = 'claude'


def set_provider(provider):
    """Select the active CLI provider ('claude' or 'gemini') for subsequent calls."""
    global _active_provider
    if provider not in PROVIDERS:
        raise ValueError(f'provedor desconhecido: {provider!r}')
    _active_provider = provider


def get_provider():
    return _active_provider


def find_cli_binary(provider=None):
    """Absolute path to the CLI binary for `provider`, or None if not installed."""
    target = provider or _active_provider
    if target == 'gemini':
        found = shutil.which('agy')
        if found:
            return found
        fallback = Path.home() / '.gemini' / 'bin' / 'agy'
        if fallback.is_file() and os.access(fallback, os.X_OK):
            return str(fallback)
        return None
    return shutil.which('claude')


def fmt_duration(seconds):
    """Compact mm:ss / h:mm:ss, for a run that can last an hour."""
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f'{hours}h{minutes:02d}m{secs:02d}s'
    return f'{minutes}m{secs:02d}s'


class ProgressWriter:
    """Writes live progress state to a JSON file for progress.html to poll.

    Best-effort and silent on failure: a broken progress file must never break the tool it
    is reporting on. Writes are atomic (temp file + rename) so the dashboard never reads a
    half-written file, and thread-safe since run_parallel() ticks from worker threads.
    """

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def write(self, **fields):
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(self.path.suffix + '.tmp')
                payload = {'updated_epoch': time.time(), **fields}
                tmp.write_text(json.dumps(payload, ensure_ascii=False))
                tmp.replace(self.path)
            except OSError:
                pass


class UsageMeter:
    """Per-phase tally of what each CLI call reports it consumed.

    The subscription meters usage, not dollars: `cost` is the CLI's own list-price
    equivalent (modelUsage[*].costBasis == "list"), useful as a relative yardstick for
    comparing runs and models against the same quota — never an amount actually billed.

    Calls are attributed to whatever phase label Clock.phase() last set. Phases run one
    after another, so every call in flight belongs to the current phase even when
    run_parallel() fans it out across threads.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.label = '-'
        self.phases = {}

    def _bucket(self):
        return self.phases.setdefault(self.label, {
            'calls': 0, 'failed': 0, 'cache_hits': 0, 'cost_usd': 0.0,
            'input_tokens': 0, 'cache_read_tokens': 0, 'output_tokens': 0,
            'api_seconds': 0.0, 'models': {},
        })

    def record_hit(self):
        with self._lock:
            self._bucket()['cache_hits'] += 1

    def record(self, envelope, failed=False, model=None):
        """Adds one CLI result envelope; `envelope` may be None when stdout was not JSON."""
        with self._lock:
            bucket = self._bucket()
            bucket['failed' if failed else 'calls'] += 1
            if not isinstance(envelope, dict):
                return
            if 'modelUsage' in envelope:
                bucket['api_seconds'] += (envelope.get('duration_api_ms') or 0) / 1000
                # modelUsage rather than the top-level usage/total_cost_usd: one call can touch
                # more than one model (the CLI runs small side requests on Haiku), and knowing
                # which model actually served the phase is the point of the comparison.
                for name, info in (envelope.get('modelUsage') or {}).items():
                    cost = info.get('costUSD') or 0
                    bucket['cost_usd'] += cost
                    bucket['input_tokens'] += (info.get('inputTokens') or 0) + \
                        (info.get('cacheCreationInputTokens') or 0)
                    bucket['cache_read_tokens'] += info.get('cacheReadInputTokens') or 0
                    bucket['output_tokens'] += info.get('outputTokens') or 0
                    bucket['models'][name] = bucket['models'].get(name, 0) + cost
            elif 'usage' in envelope:
                # Antigravity CLI (`agy`) result envelope.
                bucket['api_seconds'] += envelope.get('duration_seconds') or 0
                info = envelope.get('usage') or {}
                bucket['input_tokens'] += info.get('input_tokens') or 0
                bucket['cache_read_tokens'] += info.get('cache_read_tokens') or 0
                bucket['output_tokens'] += (info.get('output_tokens') or 0) + \
                    (info.get('thinking_tokens') or 0)
                if model:
                    bucket['models'].setdefault(model, 0)

    def as_dict(self):
        with self._lock:
            return json.loads(json.dumps(self.phases))

    def summary_lines(self):
        """Terminal table, one row per phase plus a total."""
        phases = self.as_dict()
        if not phases:
            return []
        lines = [f'  {"fase":<5}{"chamadas":>9}{"falhas":>8}{"cache":>7}'
                 f'{"entrada":>11}{"saída":>9}{"custo eq.":>11}  modelos']
        total = {'calls': 0, 'failed': 0, 'cache_hits': 0, 'input_tokens': 0,
                 'cache_read_tokens': 0, 'output_tokens': 0, 'cost_usd': 0.0}
        for label, p in phases.items():
            for key in total:
                total[key] += p[key]
            models = ', '.join(sorted(p['models'], key=p['models'].get, reverse=True))
            lines.append(self._row(label, p) + f'  {models}')
        lines.append(self._row('total', total))
        return lines

    @staticmethod
    def _row(label, p):
        tokens_in = p['input_tokens'] + p['cache_read_tokens']
        return (f'  {label:<5}{p["calls"]:>9}{p["failed"]:>8}{p["cache_hits"]:>7}'
                f'{tokens_in:>11,}{p["output_tokens"]:>9,}{"$" + format(p["cost_usd"], ".2f"):>11}')


usage = UsageMeter()


class Clock:
    """Elapsed-time reporting. Purely local — costs nothing, and a run can last long
    enough that silence is indistinguishable from a hang.

    When `progress` (a ProgressWriter) is given, every phase boundary and every
    run_parallel() completion also writes live state to a JSON file — this is what lets
    progress.html show a real ticking clock even while a single long AI call (which prints
    nothing until it returns) is in flight, instead of going silent between print()s.
    """

    def __init__(self, progress=None):
        self.start = time.monotonic()
        self.start_epoch = time.time()
        self.phase_start = self.start
        self.phase_start_epoch = self.start_epoch
        self.progress = progress
        self.tag = ''
        self.description = ''

    def total(self):
        return time.monotonic() - self.start

    def phase(self, tag, description):
        print(f'[{tag}] {description}... (decorrido {fmt_duration(self.total())})')
        self.phase_start = time.monotonic()
        self.phase_start_epoch = time.time()
        self.tag = tag
        self.description = description
        usage.label = tag
        self.tick()

    def done(self, note=''):
        elapsed = time.monotonic() - self.phase_start
        suffix = f' — {note}' if note else ''
        print(f'  concluída em {fmt_duration(elapsed)}{suffix}')
        self.tick(note=note)

    def tick(self, done=None, total=None, eta_seconds=None, note=''):
        """Refreshes the progress file with the current phase state, if one is configured.

        Called on every phase() and done() boundary, and by run_parallel() on every item
        completion — so done/total/eta_seconds stay fresh mid-phase, not just at its start
        and end.
        """
        if not self.progress:
            return
        self.progress.write(
            phase=self.tag,
            description=self.description,
            total_start_epoch=self.start_epoch,
            phase_start_epoch=self.phase_start_epoch,
            done=done,
            total=total,
            eta_seconds=eta_seconds,
            note=note,
            finished=False,
        )

    def finish(self):
        """Marks the run as finished, so the dashboard shows a final state and stops
        expecting further ticks."""
        if not self.progress:
            return
        self.progress.write(
            phase=self.tag,
            description=self.description,
            total_start_epoch=self.start_epoch,
            phase_start_epoch=self.phase_start_epoch,
            done=None, total=None, eta_seconds=None, note='',
            finished=True,
        )


def _subscription_env():
    """Environment for the CLI child, with anything that would bill per token removed."""
    return {
        k: v for k, v in os.environ.items()
        if k not in (
            'ANTHROPIC_API_KEY', 'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX',
            'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'GOOGLE_GENAI_USE_VERTEXAI', 'GOOGLE_CLOUD_PROJECT',
        )
    }


def _run_claude(prompt, cwd, model, system_prompt, allow_tools):
    """One headless CLI call. Returns the assistant's text, or raises RuntimeError."""
    cmd = [
        'claude', '-p',
        '--model', model,
        '--output-format', 'json',
        '--no-session-persistence',
        # Skips CLAUDE.md, skills, hooks and MCP servers in the child session. The user's
        # global CLAUDE.md is ~18k tokens and would be re-sent on every single call, for no
        # benefit: the rules a caller needs are passed explicitly via --append-system-prompt.
        # Unlike --bare, this leaves auth untouched, so subscription billing still applies.
        '--safe-mode',
    ]
    if allow_tools:
        # Read-only tool set: callers are structurally incapable of modifying the plugin.
        cmd += ['--tools', 'Read,Grep,Glob']
    else:
        cmd += ['--tools', '']
    if system_prompt:
        cmd += ['--append-system-prompt', system_prompt]

    result = subprocess.run(
        cmd, input=prompt, capture_output=True, text=True,
        timeout=CLAUDE_TIMEOUT, cwd=str(cwd), env=_subscription_env(),
    )
    if result.returncode != 0:
        # The CLI's own stderr on a hard failure is dominated by the benign, always-printed
        # "workspace has not been trusted" notice (this cwd is a plugin dir, never opened
        # interactively) — that line is never the actual cause. The real reason (rate limit,
        # monthly spend cap, overload) lives in stdout's JSON envelope, so prefer that.
        try:
            envelope = json.loads(result.stdout)
            err = str(envelope.get('result') or '').strip()
        except (json.JSONDecodeError, AttributeError):
            envelope, err = None, ''
        usage.record(envelope, failed=True)
        if not err:
            err = (result.stderr or result.stdout or '').strip().split('\n')[0]
        raise RuntimeError(err or f'exit {result.returncode}')

    try:
        envelope = json.loads(result.stdout)
    except json.JSONDecodeError:
        usage.record(None, failed=True)
        raise RuntimeError('resposta do CLI não é JSON')

    usage.record(envelope, failed=bool(envelope.get('is_error')))
    if envelope.get('is_error'):
        raise RuntimeError(str(envelope.get('result'))[:200])
    text = envelope.get('result')
    if not text:
        raise RuntimeError('resposta vazia')
    return text


def _parse_agy_result(stdout):
    """Extract the terminal `result` payload from `agy --output-format stream-json` output."""
    envelope = None
    for line in (stdout or '').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get('event') == 'result' and isinstance(event.get('result'), dict):
            envelope = event['result']
    return envelope


_AGY_DENY_WRITE_AND_EXEC = [
    'command(*)',
    'write_file(*)',
    'read_url(*)',
    'execute_url(*)',
    'download_url(*)',
    'mcp(*)',
]

_AGY_READ_ONLY_NOTE = (
    'RESTRIÇÃO DE FERRAMENTAS (modo somente leitura): NÃO chame `run_command`, ferramentas de '
    'escrita/edição, rede ou navegador — elas estão bloqueadas. Para inspecionar arquivos do '
    'plugin ou do core do Moodle, use apenas ferramentas de leitura (`read_file`, `grep_search`, '
    '`find_by_name`, `list_dir`).'
)

_AGY_NO_TOOLS_NOTE = (
    'RESTRIÇÃO DE FERRAMENTAS: NÃO chame nenhuma ferramenta. Responda diretamente usando apenas '
    'os dados já fornecidos no prompt.'
)


def _run_agy(prompt, cwd, model, system_prompt, allow_tools):
    """One headless Antigravity CLI (`agy`) call via stream-json stdin/stdout.

    Using stream-json avoids command-line argument length limits (10k-line batches).
    `--settings` overrides any personal `agentMode` and puts every non-read action into
    `permissions.deny` (never Ask): in headless mode an Ask action aborts the whole turn
    with an empty response, whereas a Deny rule returns a normal tool error so the model
    recovers and still outputs its JSON answer. `read_file(*)` is allowed when
    `allow_tools=True` so the auditor can also inspect Moodle core files outside the plugin.
    """
    agy_bin = find_cli_binary('gemini')
    if not agy_bin:
        raise RuntimeError('binário "agy" não encontrado')

    if allow_tools:
        permissions = {
            'allow': ['read_file(*)'],
            'deny': list(_AGY_DENY_WRITE_AND_EXEC),
        }
        tool_note = _AGY_READ_ONLY_NOTE
    else:
        permissions = {
            'deny': ['read_file(*)', *_AGY_DENY_WRITE_AND_EXEC],
        }
        tool_note = _AGY_NO_TOOLS_NOTE

    settings = {
        'agentMode': '',
        'toolPermission': 'request-review',
        'permissions': permissions,
    }
    cmd = [
        agy_bin,
        '--model', model,
        '--input-format', 'stream-json',
        '--output-format', 'stream-json',
        '--print-timeout', f'{CLAUDE_TIMEOUT}s',
        '--settings', json.dumps(settings, separators=(',', ':')),
    ]
    parts = [p for p in (system_prompt, tool_note, prompt) if p]
    full_prompt = '\n\n---\n\n'.join(parts)
    payload = json.dumps({'event': 'user', 'message': {'content': full_prompt}}, ensure_ascii=False) + '\n'

    result = subprocess.run(
        cmd, input=payload, capture_output=True, text=True,
        timeout=CLAUDE_TIMEOUT, cwd=str(cwd), env=_subscription_env(),
    )
    envelope = _parse_agy_result(result.stdout)
    if result.returncode != 0:
        err = str((envelope or {}).get('error') or '').strip()
        usage.record(envelope, failed=True, model=model)
        if not err:
            err = (result.stderr or result.stdout or '').strip().split('\n')[0]
        raise RuntimeError(err or f'exit {result.returncode}')

    if not isinstance(envelope, dict):
        usage.record(None, failed=True, model=model)
        raise RuntimeError('resposta do CLI agy sem evento result')

    failed = envelope.get('status') != 'SUCCESS'
    usage.record(envelope, failed=failed, model=model)
    if failed:
        err = str(envelope.get('error') or envelope.get('status') or 'erro')[:200]
        raise RuntimeError(err)
    text = envelope.get('response')
    if not text or not str(text).strip():
        raise RuntimeError('resposta vazia')
    return text


def _run_cli(prompt, cwd, model, system_prompt, allow_tools, provider=None):
    target = provider or _active_provider
    if target == 'gemini':
        return _run_agy(prompt, cwd, model, system_prompt, allow_tools)
    return _run_claude(prompt, cwd, model, system_prompt, allow_tools)


# What the CLI says when the subscription is out of room, as opposed to a network blip or a
# malformed reply: the monthly spend cap, the session window, or a model that needs credits.
# "rate limit" is left out on purpose — it clears within a minute, so it must not end a run.
QUOTA_PATTERN = re.compile(
    r'spend limit|session limit|usage limit|usage credits|hit your'
    r'|quota exhausted|out of quota|model quota|quota exceeded',
    re.IGNORECASE,
)


class QuotaExhausted(RuntimeError):
    """Every model the call could use refused it because the quota is spent."""


class QuotaState:
    """Remembers that the quota ran out, so the rest of the run stops asking.

    Without this, a run that hits the limit at the first batch still spawns one CLI process
    per remaining call, each failing the same way, and then writes a report from the
    nothing those calls returned.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._reason = ''

    @property
    def exhausted(self):
        return bool(self._reason)

    @property
    def reason(self):
        return self._reason

    def mark(self, reason):
        with self._lock:
            self._reason = self._reason or reason

    def reset(self):
        with self._lock:
            self._reason = ''


quota = QuotaState()


def is_quota_error(exc):
    return bool(QUOTA_PATTERN.search(str(exc)))


def call_claude(prompt, cwd, model, fallback_model, system_prompt='', allow_tools=True,
                provider=None):
    """Run a call on `model`, falling back to `fallback_model` on ANY failure.

    The CLI's own --fallback-model only covers "overloaded or not available"; exhausted
    model credits surface as a plain failure, so the retry is handled here instead.

    When both models refuse because the quota is spent, QuotaExhausted is raised and every
    later call fails at once without starting the CLI.
    """
    if quota.exhausted:
        raise QuotaExhausted(quota.reason)
    try:
        return _run_cli(prompt, cwd, model, system_prompt, allow_tools, provider=provider)
    except Exception as first:
        if not fallback_model or fallback_model == model:
            message = f'{model}: {first}'
            if is_quota_error(first):
                quota.mark(message)
                raise QuotaExhausted(message)
            raise RuntimeError(message)
        try:
            return _run_cli(prompt, cwd, fallback_model, system_prompt, allow_tools,
                            provider=provider)
        except Exception as second:
            message = f'{model}: {first}; {fallback_model}: {second}'
            if is_quota_error(first) and is_quota_error(second):
                quota.mark(message)
                raise QuotaExhausted(message)
            raise RuntimeError(message)


# --------------------------------------------------------------------------- #
#  Parallel execution with completion-order progress                           #
# --------------------------------------------------------------------------- #

def run_parallel(items, jobs, fn, label, detail_fn=None, clock=None):
    """Run fn(item) over items in a thread pool, printing progress AS EACH ONE FINISHES.

    pool.map() yields in submission order — if item 1 was slow, items 2 and 3 sat
    done-but-silent until it caught up, and a slow batch looked indistinguishable from a
    hang. as_completed() reports true completion order instead.

    The ETA is throughput extrapolated from what has completed so far (elapsed / done),
    scaled by remaining work under the same parallelism. It is a moving estimate, not a
    guarantee: it is unreliable on the very first completion (n=1 sample) and self-corrects
    as more items finish, exactly like any progress bar built on observed throughput.

    Results are returned in the ORIGINAL item order regardless of completion order, since
    callers (report ordering, cache bookkeeping) depend on it — only the printed progress
    is completion-ordered.

    `clock` (optional): when given, its tick() is called on every completion with the same
    done/total/eta_seconds, so progress.html sees per-item progress mid-phase, not just the
    phase boundaries.
    """
    n = len(items)
    if n == 0:
        return []

    results = [None] * n
    start = time.monotonic()
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        future_to_index = {pool.submit(fn, item): i for i, item in enumerate(items)}
        for future in concurrent.futures.as_completed(future_to_index):
            index = future_to_index[future]
            result = future.result()
            results[index] = result
            done += 1

            elapsed = time.monotonic() - start
            eta = ''
            eta_seconds = None
            if done < n:
                avg_per_item = elapsed / done
                remaining_wall = (n - done) * avg_per_item / min(jobs, n)
                eta = f', ETA ~{fmt_duration(remaining_wall)}'
                eta_seconds = remaining_wall
            detail = f' — {detail_fn(result)}' if detail_fn else ''
            print(f'  {label} {done}/{n}{detail} (decorrido {fmt_duration(elapsed)}{eta})')
            if clock:
                clock.tick(done=done, total=n, eta_seconds=eta_seconds)

    return results


def extract_json(text):
    """Pull the first JSON array/object out of a model response.

    Defensive on purpose: responses arrive bare, fenced, or with a sentence in front,
    and a whole batch should not be lost to a stray "Here are the findings:".

    Tries whichever of '[' / '{' appears FIRST in the text, not array-then-object in a
    fixed order. A fixed array-first order silently mis-parses a top-level OBJECT that
    contains a nested array (e.g. {"strengths": [...], ...}): the first '[' found belongs
    to the nested array, and the text's last ']' happens to close that same array, so
    json.loads() succeeds — just on the wrong, inner value, deserialising a list where a
    dict was expected. Every call site that needs a specific top-level shape (list vs dict)
    already checks isinstance() on the result, so silently returning the wrong container was
    never caught — this fixes the extraction itself instead of relying on that check to
    paper over it.
    """
    text = text.strip()
    fenced = re.search(r'```(?:json)?\s*(.*?)```', text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    candidates = []
    for opener, closer in (('[', ']'), ('{', '}')):
        start = text.find(opener)
        if start != -1:
            candidates.append((start, opener, closer))
    for _, opener, closer in sorted(candidates):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError('nenhum JSON válido na resposta')


# --------------------------------------------------------------------------- #
#  Caching — content-hash keyed, resumable                                     #
# --------------------------------------------------------------------------- #

def hash_key(prompt_version, *parts):
    """Stable short hash of the inputs that decide a call's result.

    `prompt_version` is the caller's own bump counter (their PROMPT_VERSION constant) —
    passed in rather than read from a module global, since each tool that shares this
    module owns its prompts and must be able to invalidate its cache independently.
    """
    digest = hashlib.sha256()
    digest.update(str(prompt_version).encode())
    for part in parts:
        digest.update(repr(part).encode('utf-8', errors='replace'))
    return digest.hexdigest()[:16]


def cache_path(cache_dir, franken, phase, key):
    return cache_dir / franken / phase / f'{key}.json'


class Uncached(Exception):
    """Raised by a `compute` callback to hand back `value` WITHOUT caching it.

    For a call that failed (spend limit, network, unparseable reply) and fell back to an
    empty result: caching that empty result would make every later run silently reuse
    "no findings" for input that was never actually analysed.
    """

    def __init__(self, value):
        super().__init__('uncached result')
        self.value = value


def cached(cache_dir, franken, phase, key, use_cache, compute):
    """Run `compute` unless a cached result for this exact input already exists.

    Applied to every AI phase: a run of 20+ calls that dies partway (spend limit, network,
    Ctrl-C) must resume rather than re-pay for work already done. Anything not cached here
    is money spent twice on the next attempt. `cache_dir` is the caller's own cache root
    (each tool keeps a separate directory, so clearing one never touches the other's cache).
    """
    path = cache_path(cache_dir, franken, phase, key)
    if use_cache and path.is_file():
        try:
            result = json.loads(path.read_text())
            usage.record_hit()
            return result
        except (OSError, json.JSONDecodeError):
            pass
    try:
        result = compute()
    except Uncached as exc:
        return exc.value
    if not use_cache:
        return result
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, ensure_ascii=False))
    except OSError:
        pass
    return result
