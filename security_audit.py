#!/usr/bin/env python3
"""Audit of a single Moodle plugin: deterministic tools + AI review.

Covers four finding types — security, code quality, compliance and best practice — and
the grade counts all of them, not just security.

Pipeline (see README "Auditoria de segurança"):
  A. deterministic collection (PHPStan at a high level, pattern checks from
     audit_static_checks.py, bundled-library versions, optionally moodlecheck)
  B. AI triage of the PHPStan output — separates real bugs from Moodle-idiom noise, which
     is what makes a high PHPStan level usable at all
  C. AI semantic scan, batched, with read-only tools so the agent can follow call
     chains beyond its own batch
  D. AI verification pass — every candidate from A, B and C must be confirmed or refuted:
     security ones on exploitability, the other types on whether the defect is real
  E. AI dedup pass — batches (C) and per-candidate verification (D) run in isolation
     from each other, so the same root cause found from two different angles (two
     files in different batches, or the same file read twice) survives as two
     separate findings unless something looks at the confirmed list as a whole
  F. deterministic grade + Markdown report

Every AI call runs through the local `claude` CLI against the Claude Code subscription;
API keys are stripped from the child environment so a stray ANTHROPIC_API_KEY can never
turn this into per-token billing.

Usage: security_audit.py <plugin_abs_dir> [options]  (normally via moodle-security-audit)
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

import audit_focus
import audit_language
import audit_scope
from audit_static_checks import run_static_checks
from audit_url_probe import check_url_validators
from claude_cli import (
    Clock, DEFAULT_MODELS, PROVIDERS, PROVIDER_LABELS, ProgressWriter, Uncached, cache_path,
    cached, call_claude, extract_json, find_cli_binary, fmt_duration, hash_key, quota,
    run_parallel, set_provider, usage,
)

TOOLS_DIR = Path(__file__).resolve().parent
RULES_FILE = TOOLS_DIR / 'security-rules.md'
PHPSTAN_BIN = TOOLS_DIR / 'phpstan' / 'vendor' / 'bin' / 'phpstan'
# Inherited from ~/.moodle-dev-tools.env via security-audit.sh (the CLI entry point),
# which sources it with `set -a` before invoking this script — falls back to this
# machine's own path when the wrapper isn't used or the env file doesn't exist.
MOODLE_ROOT = Path(os.environ.get('MDT_MOODLE_HTML', '/home/ubuntu/meu-moodle/html'))
MOODLE_DOCROOT = MOODLE_ROOT / 'public'
CACHE_DIR = Path.home() / '.moodle-security-audit-cache'

# Lives next to progress.html so the dashboard can poll it with a plain relative fetch()
# when both are served from this same directory (e.g. via VS Code Live Server) — no need
# to expose any path outside what is already being served.
PROGRESS_DIR = TOOLS_DIR / '.progress'

# Reports live inside the plugin, next to the code they describe, in a security-audit/
# subfolder of .plans/ — the directory this ecosystem already uses for AI assistant
# workspace files. Gitignoring .plans/ as a whole (not just the subfolder) keeps the rule
# aligned with every other tool that already writes there, and still covers this one.
REPORT_SUBDIR = '.plans/security-audit'
GITIGNORE_ENTRY = '.plans'
GITIGNORE_COMMENT = '# AI assistant session/workspace directories, not part of the plugin.'

# Bumped whenever a prompt changes, so cached results from an older prompt are not reused.
# v2: scan prompt gained extra_locations/mitigations; severity calibration rewritten.
# v3: four finding types, separate verification for non-security
#     findings, Layer 4 of the rule catalog.
# v4: L1-PERM-2 split — a wrong captype alone is info, a missing riskbitmask stays low.
#     The catalog is the system prompt but not part of the cache key, so a rule change that
#     moves a severity needs this bump to take effect on a re-run.
# v5: re-calibrated on all 67 graded public reviews — medium allowed for code_quality,
#     new Layer 4 rules (L4-BUG-1, L4-VER-*, L4-ROB-6, L4-HYG-7..9, L4-PRIV-2, L4-BP-5).
# v6: --with-tests; scan and quality verification told which rules apply inside tests/.
# v7: prompts and catalog reworded as this tool's own methodology (no outside references).
# v8: L3-SSRF-1 rewritten (validated destination = contacted one), L3-TLS-1, core defaults
#     sheet, URL validators executed in Phase A.
# v9: L4-ROB-8 (JS loop bound from stored data), L4-BP-6 (global listener leak), L4-PRIV-3 (PII in
#     the AI prompt); L4-HYG-1 now names provider labels and catch fallbacks.
# v10: "Como ler o código" (comments are claims, follow data into core, valid values of a selector
#     parameter, "core does the same" needs the same data, reframe instead of refuting); teacher
#     discount no longer caps at low when the server is the victim; L3-EXPORT-1, L2-DEL-3,
#     L4-BP-7, L4-BP-8, L4-ROB-6 widened. Gaps found comparing local_resourcestats with MDL Shield.
# v11: L4-API-8 no longer flags course libraries that section_info already loaded.
PROMPT_VERSION = '11'

CLAUDE_TIMEOUT = 900

# PHPStan identifiers that are pure PHPDoc/generics noise in a Moodle codebase. Dropped
# before AI triage — they carry no security signal and would burn quota to reject one by
# one. Anything NOT listed here goes to triage, so the filter stays conservative.
PHPSTAN_NOISE_IDENTIFIERS = {
    'missingType.iterableValue',
    'missingType.parameter',
    'missingType.property',
    'missingType.return',
    'missingType.generics',
}

SEVERITY_ORDER = ['critical', 'high', 'medium', 'low', 'info']

# The grade counts all four types, not just security: in the calibration sample (67 public
# plugin reviews, Oct 2026) only 25 of the 188 low findings were security ones.
FINDING_TYPES = ['security', 'code_quality', 'compliance', 'best_practice']
FINDING_TYPE_LABELS = {
    'security': 'segurança',
    'code_quality': 'qualidade de código',
    'compliance': 'conformidade',
    'best_practice': 'boa prática',
}

# Directories that never carry security signal worth a deep read. Their presence is still
# recorded in the inventory (test count is evidence of rigour), they are just not scanned.
SKIP_DIRS = {'amd/build', 'node_modules', 'vendor', '.git', 'docs', '.plans'}
METADATA_ONLY_DIRS = {'tests', 'lang'}
# tests/ is metadata-only by default because reading it costs a third to a half more quota
# per run, yet broken tests do count: the calibration sample has two (one inserting into a
# removed column, JS tests that can never fail). --with-tests scans it.
TESTS_DIR = 'tests'

SCAN_EXTENSIONS = {'.php', '.js', '.mustache', '.xml', '.css'}
# Scanned only where the calibration sample has findings in them: a README stating
# requirements that contradict version.php, a CI workflow with its checks switched off.
ROOT_DOC_EXTENSIONS = {'.md'}
WORKFLOW_DIR = '.github/workflows'
WORKFLOW_EXTENSIONS = {'.yml', '.yaml'}


# --------------------------------------------------------------------------- #
#  Phase 0 — inventory                                                         #
# --------------------------------------------------------------------------- #

def _is_skipped(rel):
    """True when the path lives under any never-scanned directory, at any depth.

    Matches on path segments so multi-segment entries like "amd/build" work and a file
    merely named "docs.php" is not mistaken for the docs/ directory.
    """
    parts = Path(rel).parts
    for skip in SKIP_DIRS:
        skip_parts = tuple(skip.split('/'))
        span = len(skip_parts)
        if any(parts[i:i + span] == skip_parts for i in range(len(parts) - span + 1)):
            return True
    return False


def collect_files(plugin_dir, include_tests=False):
    """Every candidate file, classified into scan tiers.

    With include_tests, tests/ moves from the metadata-only tier into the scan.
    """
    metadata_dirs = METADATA_ONLY_DIRS - ({TESTS_DIR} if include_tests else set())
    scan, metadata_only = [], []
    for path in sorted(plugin_dir.rglob('*')):
        if not path.is_file():
            continue
        rel = str(path.relative_to(plugin_dir))
        wanted = (
            path.suffix in SCAN_EXTENSIONS
            or (path.suffix in ROOT_DOC_EXTENSIONS and '/' not in rel)
            or (path.suffix in WORKFLOW_EXTENSIONS and rel.startswith(WORKFLOW_DIR + '/'))
        )
        if not wanted or _is_skipped(rel):
            continue
        try:
            lines = len(path.read_text(encoding='utf-8', errors='replace').splitlines())
        except OSError:
            continue
        entry = {'rel': rel, 'lines': lines}
        if any(rel == d or rel.startswith(d + '/') for d in metadata_dirs):
            metadata_only.append(entry)
        else:
            scan.append(entry)
    return scan, metadata_only


def read_version_php(plugin_dir):
    """Parse the handful of version.php fields that belong in the report header."""
    path = plugin_dir / 'version.php'
    info = {}
    if not path.is_file():
        return info
    content = path.read_text(encoding='utf-8', errors='replace')
    for field in ('component', 'release'):
        match = re.search(rf"\$plugin->{field}\s*=\s*'([^']*)'", content)
        if match:
            info[field] = match.group(1)
    for field in ('version', 'requires'):
        match = re.search(rf'\$plugin->{field}\s*=\s*(\d+)', content)
        if match:
            info[field] = match.group(1)
    return info


def build_inventory(plugin_dir, scan, metadata_only):
    """Attack-surface facts that the report header states and the prompts rely on."""
    entry_points, external_ws = [], []
    for entry in scan:
        path = plugin_dir / entry['rel']
        if path.suffix != '.php':
            continue
        content = path.read_text(encoding='utf-8', errors='replace')
        if re.search(r'require(_once)?\s*\(?[^;]*config\.php', content):
            entry_points.append(entry['rel'])
        if entry['rel'].startswith('classes/external/'):
            external_ws.append(entry['rel'])

    # Behat .feature files are counted straight from disk: collect_files() keeps only the
    # scannable extensions, so reading them from metadata_only would always find none.
    features = [
        str(p.relative_to(plugin_dir)) for p in sorted((plugin_dir / 'tests').rglob('*.feature'))
        if p.is_file() and not _is_skipped(str(p.relative_to(plugin_dir)))
    ]
    # Read from both tiers: with --with-tests the test files sit in the scan tier instead.
    test_files = [e['rel'] for e in scan + metadata_only
                  if e['rel'].startswith(TESTS_DIR + '/')] + features
    return {
        'files_scanned': len(scan),
        'lines_scanned': sum(e['lines'] for e in scan),
        'entry_points': entry_points,
        'external_ws': external_ws,
        'has_privacy': (plugin_dir / 'classes' / 'privacy').is_dir(),
        'has_backup': (plugin_dir / 'backup' / 'moodle2').is_dir(),
        'has_access': (plugin_dir / 'db' / 'access.php').is_file(),
        'has_thirdparty': (plugin_dir / 'thirdpartylibs.xml').is_file(),
        'tests_dir_files': len(test_files),
        'phpunit_tests': len([f for f in test_files if f.endswith('_test.php')]),
        'behat_features': len(features),
    }


# --------------------------------------------------------------------------- #
#  Phase A — deterministic collection                                          #
# --------------------------------------------------------------------------- #

def run_phpstan(plugin_dir, level):
    """PHPStan with JSON output. Returns (messages, error_or_None).

    The NEON is built here rather than shelling out to phpstan.sh because that wrapper
    prints its human-readable table and offers no --error-format passthrough; the config
    itself is the same five parameters.
    """
    if not PHPSTAN_BIN.is_file():
        return [], 'phpstan não instalado (rode composer install em phpstan/)'

    paths = []
    if (plugin_dir / 'classes').is_dir():
        paths.append(str(plugin_dir / 'classes'))
    for name in ('lib.php', 'locallib.php', 'renderer.php', 'externallib.php'):
        if (plugin_dir / name).is_file():
            paths.append(str(plugin_dir / name))
    if not paths:
        return [], None

    neon = tempfile.NamedTemporaryFile('w', suffix='.neon', delete=False)
    neon.write('parameters:\n')
    neon.write(f'    level: {level}\n')
    neon.write('    phpVersion: 80200\n')
    neon.write('    paths:\n')
    for p in paths:
        neon.write(f'        - {p}\n')
    neon.write('    moodle:\n')
    neon.write(f'        rootDirectory: {MOODLE_ROOT}\n')
    neon.close()

    try:
        proc = subprocess.run(
            [str(PHPSTAN_BIN), 'analyse', '-c', neon.name,
             '--memory-limit=2G', '--no-progress', '--error-format=json'],
            capture_output=True, text=True, timeout=900,
        )
        data = json.loads(proc.stdout or '{}')
    except (subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        return [], f'phpstan falhou: {exc}'
    finally:
        os.unlink(neon.name)

    messages = []
    for filepath, info in data.get('files', {}).items():
        try:
            rel = str(Path(filepath).relative_to(plugin_dir))
        except ValueError:
            rel = filepath
        for msg in info.get('messages', []):
            identifier = msg.get('identifier') or ''
            if identifier in PHPSTAN_NOISE_IDENTIFIERS:
                continue
            messages.append({
                'file': rel,
                'line': msg.get('line'),
                'message': msg.get('message', ''),
                'identifier': identifier,
            })
    return messages, None


def check_thirdparty_libs(plugin_dir):
    """Bundled third-party libraries and their pinned versions.

    Not a vulnerability by itself — it hands the AI triage the facts it needs to judge
    whether a pinned version is old enough to matter. No tool in this repo checked this
    before, and an outdated bundled library is a real CVE surface.
    """
    path = plugin_dir / 'thirdpartylibs.xml'
    if not path.is_file():
        return []
    content = path.read_text(encoding='utf-8', errors='replace')
    libs = []
    for block in re.findall(r'<library>(.*?)</library>', content, re.S):
        def field(name):
            match = re.search(rf'<{name}>(.*?)</{name}>', block, re.S)
            return match.group(1).strip() if match else ''
        libs.append({
            'name': field('name'),
            'version': field('version'),
            'location': field('location'),
        })
    return libs


def run_moodlecheck(plugin_dir):
    """local_moodlecheck (PHPDoc) — opt-in, release-readiness rather than security."""
    cli = MOODLE_DOCROOT / 'local' / 'moodlecheck' / 'cli' / 'moodlecheck.php'
    if not cli.is_file():
        return [], 'local_moodlecheck não instalado'
    try:
        proc = subprocess.run(
            ['php', str(cli), f'--path={plugin_dir}', '--format=text'],
            capture_output=True, text=True, timeout=300,
        )
    except subprocess.TimeoutExpired:
        return [], 'moodlecheck: timeout'
    return [ln for ln in proc.stdout.splitlines() if ln.strip()], None


# --------------------------------------------------------------------------- #
#  Phase B — AI triage of deterministic output                                 #
# --------------------------------------------------------------------------- #

TRIAGE_PROMPT = """Você recebe mensagens do PHPStan sobre um plugin Moodle. Classifique CADA uma.

Contexto que importa: Moodle usa stdClass do $DB em todo lugar, arrays sem generics e APIs
legadas. Muita mensagem de PHPStan é idioma normal de Moodle, não bug. Outras são bug real
sério (API que não existe, comparação sempre falsa, acesso a propriedade de algo que pode
ser false, retorno faltando).

Leia o código ao redor de cada linha citada antes de decidir. Use as ferramentas de leitura.

Classifique cada mensagem como:
- "real_bug": defeito verdadeiro que pode quebrar em produção
- "security_relevant": defeito verdadeiro COM consequência de segurança
- "moodle_idiom_noise": idioma normal de Moodle, PHPStan sendo pedante

Responda APENAS com um array JSON, um objeto por mensagem, na mesma ordem:
[{"index": 0, "verdict": "real_bug", "reason": "uma frase"}]

Mensagens:
"""


def triage_phpstan(messages, plugin_dir, franken, model, fallback, rules, jobs, use_cache,
                    clock=None):
    """Classify PHPStan messages in chunks; returns messages with a 'verdict' key."""
    if not messages:
        return []

    chunks = [messages[i:i + 25] for i in range(0, len(messages), 25)]

    def run_chunk(chunk):
        def compute():
            listing = '\n'.join(
                f'{i}. {m["file"]}:{m["line"]} [{m["identifier"]}] {m["message"]}'
                for i, m in enumerate(chunk)
            )
            try:
                text = call_claude(audit_language.ptbr(TRIAGE_PROMPT) + listing, plugin_dir, model,
                                   fallback, rules)
                verdicts = extract_json(text)
            except Exception as exc:
                print(f'  aviso: triagem de um bloco falhou ({exc})', file=sys.stderr)
                raise Uncached([])
            out = []
            for item in verdicts:
                idx = item.get('index')
                if not isinstance(idx, int) or not 0 <= idx < len(chunk):
                    continue
                entry = dict(chunk[idx])
                entry['verdict'] = item.get('verdict', 'moodle_idiom_noise')
                entry['reason'] = item.get('reason', '')
                out.append(entry)
            return out

        return cached(CACHE_DIR, franken, 'triage', hash_key(PROMPT_VERSION, chunk),
                     use_cache, compute)

    results = run_parallel(chunks, jobs, run_chunk, 'bloco',
                           detail_fn=lambda r: f'{len(r)} classificado(s)', clock=clock)
    triaged = []
    for result in results:
        triaged.extend(result)
    return triaged


# --------------------------------------------------------------------------- #
#  Phase C — AI semantic scan                                                  #
# --------------------------------------------------------------------------- #

SCAN_PROMPT = """Você é um revisor de plugins Moodle. Analise os arquivos listados abaixo
procurando achados dos QUATRO tipos do catálogo do seu prompt de sistema: vulnerabilidades de
segurança (Camadas 1-3) e defeitos de qualidade, conformidade e boa prática (Camada 4).

Segurança vem primeiro: um XSS ou um acesso indevido pesa mais que qualquer achado de
qualidade. Mas não pare aí — a nota desta auditoria conta os quatro tipos, e um único "low"
de qualidade já tira o A+.

Leia cada arquivo por completo com a ferramenta Read. Você PODE e DEVE ler outros arquivos do
plugin (Grep/Glob/Read) quando precisar confirmar um achado — seguir a cadeia de chamada é o
que separa achado real de suposição. Para confirmar como o core se comporta (o que uma API
exige, se uma função existe na versão mínima do plugin), leia o código do core do Moodle.

Siga a seção "Como ler o código" do catálogo: comentário e docblock são afirmações a conferir
(no core, quando falam do core), um aviso em docblock ("não é seguro para HTML") manda procurar
todo caminho até o destino proibido, e o dado é seguido até o destino final, inclusive dentro
do core. Parâmetro que escolhe formato, tipo ou classe e só tem o tipo validado: enumere os
valores VÁLIDOS que a interface não oferece.

Procure ativamente, além das regras de segurança:
- o mesmo dado sensível exposto por dois caminhos com decisões de acesso diferentes
  (L2-AUTHZ-1);
- export com \\core\\dataformat: formato sem allow-list e célula com texto decodificado de
  entidades chegando aos writers html/pdf (L3-EXPORT-1);
- tabela chaveada por cmid limpa só por course_module_deleted, que a exclusão de curso não
  dispara, ou por purge do site inteiro (L2-DEL-3);
- dado pessoal de estudante atrás de capability de edição emprestada do core (L4-BP-7); tabela
  por usuário × item consultada por userid sem índice que comece por userid (L4-BP-8); export
  ou relatório que monta o produto de duas listas inteiro na memória (L4-ROB-6);
- estados que a escrita deixa criar e a leitura rejeita para sempre (L4-ROB-2);
- formulários sem validation() para limites que, violados, quebram a atividade (L4-ROB-1);
- APIs do core contornadas (L4-API-*), Privacy Provider declarando menos do que o plugin
  grava (L4-PRIV-1), texto fixo visível ao usuário (L4-HYG-1);
- capability dada a papel de curso (professor, estudante) mas checada só no contexto de
  sistema, onde esse papel não vale (L4-ROB-7): o recurso some para quem deveria usá-lo.

Arquivos de tests/ (quando estiverem no lote) seguem a lista "Quais regras valem dentro de
tests/" do catálogo: lá só valem L4-TEST-1, L4-TEST-2, cabeçalho GPL e sintaxe depreciada. Gravar direto
em tabela, texto fixo, $_POST simulado e consulta em laço são normais num teste.

Seja conservador: só reporte o que tiver certeza. Nada de formatação de código nem PHPDoc.
Para achados que não são de segurança, aplique a régua low/info do catálogo à risca: "low"
exige cenário concreto de falha, contorno de API do core ou descumprimento da Privacy API;
o resto é "info". Fora de "security", "medium" só para "code_quality" que desliga por
completo uma funcionalidade principal (L4-BUG-1); "high"/"critical" só para "security".

Responda APENAS com um array JSON (vazio se nada encontrado):
[{
  "title": "título curto",
  "finding_type": "security | code_quality | compliance | best_practice",
  "severity": "critical|high|medium|low|info",
  "category": "security: uma das 15 categorias oficiais; demais tipos: vocabulário da Camada 4",
  "rule_id": "id da regra do catálogo, ex. L2-XSS-1, L4-ROB-2",
  "file": "caminho/relativo.php",
  "line": 123,
  "extra_locations": [{"file": "outro.mustache", "line": 95}],
  "description": "o que está errado e por quê",
  "exploitable_by": "security: quem consegue explorar; demais tipos: em que situação o defeito aparece",
  "impact": "blast radius concreto",
  "mitigations": "proteções que JÁ existem e limitam o impacto (string vazia se nenhuma)",
  "recommendation": "correção específica"
}]

"file"/"line" apontam a ocorrência PRINCIPAL; use "extra_locations" para as demais ocorrências
do mesmo problema. O trecho de código é extraído automaticamente do arquivo — não o copie.

Arquivos deste lote:
"""


def build_batches(scan_files, batch_lines):
    """Pack files into line-budgeted batches, keeping same-directory files together."""
    ordered = sorted(scan_files, key=lambda e: (str(Path(e['rel']).parent), e['rel']))
    batches, current, total = [], [], 0
    for entry in ordered:
        if current and total + entry['lines'] > batch_lines:
            batches.append(current)
            current, total = [], 0
        current.append(entry)
        total += entry['lines']
    if current:
        batches.append(current)
    return batches


def _batch_key(plugin_dir, batch, focus='all'):
    """Content hash, so fixing one file only invalidates the batches containing it.

    The focus is part of the key because a security scan and a quality scan of the same file
    answer different questions; `all` keeps the key it always had, so earlier scans stay cached.
    """
    contents = []
    for entry in batch:
        try:
            contents.append((entry['rel'], (plugin_dir / entry['rel']).read_bytes()))
        except OSError:
            contents.append((entry['rel'], b''))
    if focus != 'all':
        return hash_key(PROMPT_VERSION, focus, contents)
    return hash_key(PROMPT_VERSION, contents)


def scan_batches(batches, plugin_dir, franken, model, fallback, rules, jobs, use_cache,
                 clock=None, failures=None, focus='all'):
    """Scan every batch; `failures`, when given, receives the batches that could not be read.

    A failed batch contributes no candidates and is not cached, so the next run retries it.
    The caller needs the count: a scan with failed batches has not looked at the whole plugin
    and must not be graded as if it had.
    """
    def run_batch(batch):
        def compute():
            listing = '\n'.join(f'- {e["rel"]} ({e["lines"]} linhas)' for e in batch)
            try:
                prompt = audit_focus.scan_prompt(focus, SCAN_PROMPT)
                text = call_claude(audit_language.ptbr(prompt) + listing, plugin_dir, model,
                                   fallback, rules)
                findings = extract_json(text)
                return findings if isinstance(findings, list) else []
            except Exception as exc:
                print(f'  aviso: um lote falhou ({exc})', file=sys.stderr)
                if failures is not None:
                    failures.append(batch)
                raise Uncached([])

        return cached(CACHE_DIR, franken, 'scan', _batch_key(plugin_dir, batch, focus),
                     use_cache, compute)

    results = run_parallel(batches, jobs, run_batch, 'lote',
                           detail_fn=lambda r: f'{len(r)} candidato(s)', clock=clock)
    all_findings = []
    for result in results:
        all_findings.extend(result)
    return all_findings


# --------------------------------------------------------------------------- #
#  Phase D — verification                                                      #
# --------------------------------------------------------------------------- #

# Bumped when the verification answer changes (a new field, the language), so cached verdicts from
# before are redone.
# It is kept apart from PROMPT_VERSION on purpose: that one also keys the scan cache, which is
# the expensive part of a run and does not change when only the verification prompt does.
VERIFY_REVISION = 'sweep2-ptbr'

VERIFY_PROMPT = """Verifique se este achado de segurança em um plugin Moodle é REAL e EXPLORÁVEL.

Leia o código citado e o que for necessário ao redor. Quando a exploração depender do que o
core faz com o valor (writer de export, renderer, biblioteca de PDF, cliente HTTP, o que uma
API confere ou não), leia o código do core do Moodle: não decida pelo nome da função nem por um
comentário do plugin. Seja cético: a maioria dos candidatos não sobrevive a uma leitura
cuidadosa. Mas aplique a seção "Como ler o código" do catálogo antes de refutar:
- teste as variantes da hipótese, não só a que veio escrita. Parâmetro validado só pelo tipo:
  experimente os valores VÁLIDOS que a interface não oferece, não só o inválido que dá erro;
- "o core faz igual" só refuta se o core passa por ali um dado equivalente (mesma origem, mesmo
  escape);
- se a regra, a severidade ou o cenário do candidato estão errados mas o defeito existe no
  mesmo trecho, confirme com o enquadramento corrigido em vez de refutar.

Lembre que em Moodle professor e admin são papéis CONFIÁVEIS por design: exigir professor para
plantar o ataque desconta cerca de um nível da severidade. Fica em "low" quando o impacto não
sai de quem já tinha o privilégio. Não fica em "low" quando a vítima é outra pessoa (o payload
roda na sessão de um estudante ou de um manager) ou o próprio servidor e a rede interna (SSRF,
leitura de arquivo do servidor).

Arquivo em tests/ não é superfície de ataque: o teste não roda em produção. Refute um achado
de segurança num arquivo de tests/, a não ser que o código de produção carregue esse arquivo
(aí o defeito está no código que carrega).

Se o defeito é real mas NÃO é de segurança (ninguém ganha acesso, dado ou poder indevido —
o pior desfecho é a funcionalidade quebrar ou ficar frágil), confirme reclassificando:
"finding_type" com um dos tipos não-segurança do catálogo e "category" do vocabulário da
Camada 4, e severidade pela régua low/info dele.

Responda APENAS com JSON:
{"verdict": "confirmed|refuted", "severity": "critical|high|medium|low|info",
 "finding_type": "security | code_quality | compliance | best_practice",
 "category": "categoria final",
 "reason": "por que confirma ou refuta, citando o código",
 "poc": "passo a passo da exploração, se confirmado como security",
 "sweep_pattern": "como varrer o resto do plugin atrás do mesmo defeito (grep ou pergunta objetiva)"}

"sweep_pattern": como varrer o RESTO do plugin atrás do MESMO defeito, em 1 ou 2 linhas: uma
busca (grep/regex com os nomes reais) ou uma pergunta objetiva sobre o código. Quem lê o
relatório usa isso para achar os irmãos do achado antes de dar o problema por fechado. Use
string vazia só se o defeito é pontual e não se repete por padrão.

Achado:
"""

VERIFY_QUALITY_PROMPT = """Verifique se este achado de qualidade, conformidade ou boa prática
em um plugin Moodle é REAL. Ele não é uma alegação de vulnerabilidade: a pergunta não é "dá
para explorar?", e sim "o defeito existe e importa?".

Leia o código citado, o que for necessário ao redor e, quando o achado depender de como o
core se comporta (o que uma API exige, se uma função existe na versão mínima declarada em
$plugin->requires), o código do core do Moodle. Seja cético: refute quando
- o código já trata o caso em outro lugar (validação no servidor, wrapper que aplica a regra,
  guarda em outra camada);
- o padrão é o recomendado pelo próprio core ou pelo template oficial, ou não existe API do
  core para fazer aquilo (mas "o core faz igual" só vale se o core aplica o padrão ao mesmo
  tipo de dado; e um comentário do plugin dizendo o que o core faz não prova nada: confira no
  core);
- o "defeito" depende de uma situação que o plugin não deixa acontecer;
- o arquivo está em tests/ e a regra citada não está entre as que valem para testes (lista
  "Quais regras valem dentro de tests/" do catálogo).

Se confirmar, decida a severidade pela régua do catálogo — é ela que separa A de A+:
- "low": cenário concreto de falha (entrada ou configuração real → resultado errado,
  funcionalidade quebrada, dado perdido ou incoerente), contorno de API do core que existe
  para aquilo, ou descumprimento da Privacy API;
- "info": higiene sem cenário de falha (código morto, fragilidade hipotética a mudança futura,
  ausência de testes).
- "medium": só para code_quality, quando o defeito desliga por completo uma funcionalidade
  principal para todo mundo numa configuração comum (L4-BUG-1).
Nunca acima disso. Se durante a leitura você perceber que o defeito é na verdade de
segurança (alguém ganha acesso, dado ou poder indevido), confirme com "finding_type":
"security", uma das 15 categorias oficiais e a severidade de segurança correspondente.

Responda APENAS com JSON:
{"verdict": "confirmed|refuted", "severity": "medium|low|info (ou severidade de segurança)",
 "finding_type": "code_quality | compliance | best_practice | security",
 "category": "categoria final",
 "reason": "por que confirma ou refuta, citando o código",
 "poc": "cenário concreto: passos, entrada ou configuração → resultado errado",
 "sweep_pattern": "como varrer o resto do plugin atrás do mesmo defeito (grep ou pergunta objetiva)"}

"sweep_pattern": como varrer o RESTO do plugin atrás do MESMO defeito, em 1 ou 2 linhas: uma
busca (grep/regex com os nomes reais) ou uma pergunta objetiva sobre o código. Quem lê o
relatório usa isso para achar os irmãos do achado antes de dar o problema por fechado. Use
string vazia só se o defeito é pontual e não se repete por padrão.

Achado:
"""


def normalize_finding(finding):
    """Coerce the type/severity pair into the combinations the grade understands.

    Anything without a known finding_type is treated as security (every finding was security
    before the four types existed, so older JSON reports stay meaningful). Outside security
    the catalog caps severity: code_quality may reach medium (a bug that switches a main
    feature off entirely — the calibration sample has two such cases), compliance and
    best_practice stop at low.
    """
    if finding.get('finding_type') not in FINDING_TYPES:
        finding['finding_type'] = 'security'
    if finding.get('severity') not in SEVERITY_ORDER:
        finding['severity'] = 'info'
    ftype, severity = finding['finding_type'], finding['severity']
    if ftype == 'code_quality' and severity in ('critical', 'high'):
        finding['severity'] = 'medium'
    elif ftype in ('compliance', 'best_practice') and severity in ('critical', 'high',
                                                                   'medium'):
        finding['severity'] = 'low'
    return finding


def verify_findings(findings, plugin_dir, franken, model, fallback, rules, jobs, use_cache,
                    clock=None):
    """Confirm or refute each candidate independently.

    Deliberately one call per candidate rather than batched: the sceptical, focused reading
    is what produces the conservative tone, and bundling several findings into one prompt
    dilutes it. The cost is bounded by caching instead.

    Security candidates get the exploitability question; the other three types get a prompt
    about whether the defect is real and where it falls on the low/info line, since asking
    "can this be exploited?" about a missing form validation refutes everything. Either
    verifier may move a finding to another type. Static-check facts marked `deterministic`
    are taken as confirmed without a call.
    """
    def run_one(finding):
        if finding.get('deterministic'):
            finding['verdict'] = 'confirmed'
            finding['verify_reason'] = 'fato determinístico, sem verificação por IA'
            finding.setdefault('poc', '')
            finding.setdefault('sweep_pattern', '')
            return normalize_finding(finding)

        prompt = (VERIFY_PROMPT if finding.get('finding_type', 'security') == 'security'
                  else VERIFY_QUALITY_PROMPT)

        def compute():
            payload = json.dumps(finding, ensure_ascii=False, indent=2)
            try:
                text = call_claude(audit_language.ptbr(prompt) + payload, plugin_dir, model,
                                   fallback, rules)
                result = extract_json(text)
                # extract_json() is shared with the phase C scan, which expects a JSON
                # array; it returns whichever bracket type it finds first in the raw
                # text, so a stray "[" earlier in the model's prose (e.g. a footnote-
                # style reference) can make it return a list here instead of the single
                # object VERIFY_PROMPT asks for. Treat that the same as a parse failure.
                if not isinstance(result, dict):
                    raise ValueError(f'esperava um objeto JSON, recebeu {type(result).__name__}')
                return result
            except Exception as exc:
                # A failed verification must never silently promote an unverified candidate,
                # and must not pass for a refutation either: it is reported as unverified.
                return {'verdict': 'unverified', 'reason': f'verificação falhou: {exc}'}

        # A failed verification is not cached: the next run should retry it, not inherit
        # a refusal caused by a spend limit or a network blip.
        key = hash_key(PROMPT_VERSION, VERIFY_REVISION, finding.get('finding_type'),
                       finding.get('title'), finding.get('file'), finding.get('line'),
                       finding.get('description'))
        path = cache_path(CACHE_DIR, franken, 'verify', key)
        result = None
        if use_cache and path.is_file():
            try:
                result = json.loads(path.read_text())
            except (OSError, json.JSONDecodeError):
                result = None
        if result is None:
            result = compute()
            transient = str(result.get('reason', '')).startswith('verificação falhou')
            if use_cache and not transient:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(result, ensure_ascii=False))
                except OSError:
                    pass

        finding['verdict'] = result.get('verdict', 'refuted')
        finding['verify_reason'] = result.get('reason', '')
        finding['poc'] = result.get('poc', '')
        finding['sweep_pattern'] = str(result.get('sweep_pattern') or '').strip()
        if result.get('finding_type') in FINDING_TYPES:
            finding['finding_type'] = result['finding_type']
        if result.get('category'):
            finding['category'] = result['category']
        if result.get('severity') in SEVERITY_ORDER:
            finding['severity'] = result['severity']
        return normalize_finding(finding)

    def detail(finding):
        title = (finding.get('title') or '')[:40]
        return f'{finding.get("verdict")} — {title}'

    return run_parallel(findings, jobs, run_one, 'achado', detail_fn=detail, clock=clock)


# --------------------------------------------------------------------------- #
#  Phase E — dedup                                                             #
# --------------------------------------------------------------------------- #

DEDUP_PROMPT = """Você recebe uma lista de achados (de segurança, qualidade, conformidade e boa
prática) de uma auditoria de plugin Moodle. Cada achado veio de um lote de varredura
independente (Fase C), de uma checagem determinística ou do PHPStan, e foi verificado
isoladamente (Fase D) — nenhum lote ou verificação teve visibilidade dos demais achados.
Por isso, o MESMO problema pode ter sido relatado mais de uma vez: uma vez por cada
arquivo que participa do mesmo fluxo (ex.: a rota de leitura e a rota de escrita do mesmo
bug de autorização), ou duas vezes dentro do mesmo arquivo quando duas partes dele exibem o
mesmo sintoma (ex.: uma função que declara metadata incompleta e outra que exporta os dados
de acordo com essa mesma metadata incompleta).

Agrupe os achados que descrevem a MESMA causa raiz — ou seja, corrigir um automaticamente
resolve o outro. NÃO agrupe achados que só compartilham categoria, arquivo ou severidade por
coincidência; eles precisam ser genuinamente o mesmo problema.

Para cada grupo de 2+ achados duplicados, escolha "primary": o índice do achado com a
descrição, prova de conceito e correção recomendada mais completas e específicas — é esse
que sobrevive no relatório final; os demais do grupo são consolidados dentro dele.

Responda APENAS com JSON:
{"groups": [{"indices": [0, 3], "primary": 0, "reason": "uma frase: qual é a causa raiz comum"}]}

Se nenhum achado for duplicado, responda {"groups": []}.

Achados (um por índice):
"""


def dedupe_findings(findings, plugin_dir, franken, model, fallback, rules, use_cache,
                    clock=None):
    """Merges findings that independently describe the same root cause.

    One call over the whole list rather than the O(n^2) alternative of comparing every
    pair — cheap because this runs on the already-small confirmed list (Phase D has
    already filtered out everything that didn't survive verification), not on the raw
    candidate count.
    """
    if len(findings) < 2:
        return findings

    payload = json.dumps([
        {
            'index': i,
            'title': f.get('title'),
            'file': f.get('file'),
            'line': f.get('line'),
            'finding_type': f.get('finding_type'),
            'category': f.get('category'),
            'severity': f.get('severity'),
            # Trimmed: the model only needs enough to judge "same root cause", not the
            # full write-up — keeps this single call cheap regardless of how detailed
            # Phase C's descriptions were.
            'description': (f.get('description') or '')[:400],
        }
        for i, f in enumerate(findings)
    ], ensure_ascii=False, indent=2)

    def compute():
        try:
            text = call_claude(audit_language.ptbr(DEDUP_PROMPT) + payload, plugin_dir, model,
                               fallback, rules)
            data = extract_json(text)
            groups = data.get('groups') if isinstance(data, dict) else None
            return groups if isinstance(groups, list) else []
        except Exception as exc:
            print(f'  aviso: deduplicação falhou ({exc})', file=sys.stderr)
            raise Uncached([])

    key = hash_key(PROMPT_VERSION, [
        (f.get('title'), f.get('file'), f.get('line'), f.get('description'))
        for f in findings
    ])
    groups = cached(CACHE_DIR, franken, 'dedupe', key, use_cache, compute)

    merged_away = set()
    for group in groups:
        if not isinstance(group, dict):
            continue
        indices = [i for i in group.get('indices', [])
                  if isinstance(i, int) and 0 <= i < len(findings)]
        if len(indices) < 2 or any(i in merged_away for i in indices):
            # A finding already merged into an earlier group is not merged a second
            # time — keeps the result a simple partition instead of chasing
            # overlapping/chained groups the model should not have produced anyway.
            continue

        primary = group.get('primary')
        if primary not in indices:
            primary = min(indices)
        others = [i for i in indices if i != primary]

        survivor = findings[primary]
        extras = list(survivor.get('extra_locations') or [])
        for i in others:
            other = findings[i]
            extras.append({'file': other.get('file'), 'line': other.get('line')})
            extras.extend(other.get('extra_locations') or [])
        survivor['extra_locations'] = extras

        # The more severe of the merged verdicts wins — two independent readings of the
        # same root cause disagreeing on severity is not a reason to under-report it.
        severities = [survivor.get('severity', 'info')]
        severities += [findings[i].get('severity', 'info') for i in others]
        survivor['severity'] = min(
            severities,
            key=lambda s: SEVERITY_ORDER.index(s) if s in SEVERITY_ORDER else len(SEVERITY_ORDER),
        )

        # Same rule for the type: if any reading saw a security impact, the merged finding
        # is a security one.
        if any(findings[i].get('finding_type') == 'security' for i in others):
            survivor['finding_type'] = 'security'
        normalize_finding(survivor)

        reason = (group.get('reason') or '').strip()
        if reason:
            survivor['dedup_note'] = reason

        merged_away.update(others)

    if not merged_away:
        return findings
    return [f for i, f in enumerate(findings) if i not in merged_away]


# --------------------------------------------------------------------------- #
#  Phase F — grade and report                                                  #
# --------------------------------------------------------------------------- #

LANG_BY_SUFFIX = {'.php': 'php', '.js': 'javascript', '.mustache': 'html',
                  '.css': 'css', '.xml': 'xml', '.md': 'markdown', '.yml': 'yaml',
                  '.yaml': 'yaml'}


def extract_snippet(plugin_dir, rel, line, context=3):
    """Pull the offending lines out of the file, with a little context around them.

    Done in Python rather than asking the model to quote the code: the file on disk is the
    source of truth, so the snippet can never drift from what is actually there.
    """
    if not rel or not isinstance(line, int) or line < 1:
        return None
    path = plugin_dir / rel
    if not path.is_file():
        return None
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return None
    start = max(0, line - 1 - context)
    end = min(len(lines), line + context)
    if start >= end:
        return None
    numbered = []
    for offset, text in enumerate(lines[start:end], start=start + 1):
        marker = '>' if offset == line else ' '
        numbered.append(f'{marker} {offset:>5} | {text}')
    return {
        'lang': LANG_BY_SUFFIX.get(path.suffix, ''),
        'code': '\n'.join(numbered),
    }


def attach_snippets(findings, plugin_dir):
    """Decorate every finding (and each of its extra locations) with its code snippet."""
    for finding in findings:
        finding['snippet'] = extract_snippet(plugin_dir, finding.get('file'),
                                             finding.get('line'))
        for extra in finding.get('extra_locations') or []:
            if isinstance(extra, dict):
                extra['snippet'] = extract_snippet(plugin_dir, extra.get('file'),
                                                   extra.get('line'))
    return findings


def ensure_report_dir(plugin_dir):
    """Return <plugin>/.plans/security-audit, creating it and gitignoring .plans/ when needed.

    The report is written inside the plugin on purpose, but it must never become a tracked
    file: a security report naming exploitable lines does not belong in a public plugin
    repository. So the .gitignore entry is guaranteed here rather than assumed.
    """
    report_dir = plugin_dir / REPORT_SUBDIR
    report_dir.mkdir(parents=True, exist_ok=True)

    gitignore = plugin_dir / '.gitignore'
    if gitignore.is_file():
        existing = gitignore.read_text(encoding='utf-8')
        entries = {line.strip().rstrip('/') for line in existing.splitlines()}
        if GITIGNORE_ENTRY not in entries:
            separator = '' if existing.endswith('\n') else '\n'
            gitignore.write_text(
                f'{existing}{separator}\n{GITIGNORE_COMMENT}\n{GITIGNORE_ENTRY}\n',
                encoding='utf-8')
            print(f'  {GITIGNORE_ENTRY} adicionado ao .gitignore do plugin')
    else:
        gitignore.write_text(f'{GITIGNORE_COMMENT}\n{GITIGNORE_ENTRY}\n', encoding='utf-8')
        print(f'  .gitignore criado com {GITIGNORE_ENTRY}')

    return report_dir


def severity_counts(findings):
    counts = {s: 0 for s in SEVERITY_ORDER}
    for finding in findings:
        severity = finding.get('severity', 'info')
        counts[severity] = counts.get(severity, 0) + 1
    return counts


INCONCLUSIVE_GRADE = 'Inconclusiva'


def incomplete_reason(info):
    """Why a run produced no grade, in one sentence for the report and the terminal."""
    parts = []
    if info.get('failed_batches'):
        parts.append(f'{info["failed_batches"]} de {info["total_batches"]} lote(s) da varredura '
                     'não foram lidos')
    if info.get('unverified'):
        parts.append(f'{info["unverified"]} candidato(s) ficaram sem verificação')
    cause = ' (cota esgotada)' if info.get('quota') else ''
    return ' e '.join(parts) + cause + '; nenhuma nota foi calculada'


def effective_groups(plugin_dir, config):
    """(groups, suggested): the configured groups, or suggested ones for a big plugin without any.

    The suggestion is computed from the whole plugin, tests/ included, so the tests groups exist
    and a run that names one reads tests/. It is not saved: `--save-groups` does that.
    """
    if config['groups']:
        return config['groups'], False
    scan, _ = collect_files(plugin_dir, include_tests=True)
    scan, _ = audit_scope.apply_ignore(scan, config['ignore'])
    groups = audit_scope.suggest_groups(scan)
    return groups, bool(groups)


def print_groups(scan_files, ignored_files, groups, suggested=False, plugin_dir=None):
    """--list-groups: how the plugin splits into its groups (configured or suggested)."""
    total = sum(e['lines'] for e in scan_files)
    print(f'{len(scan_files)} arquivos, {total} linhas na leitura'
          + (f' ({len(ignored_files)} arquivos fora, {sum(e["lines"] for e in ignored_files)}'
             ' linhas)' if ignored_files else ''))
    if not groups:
        print('nenhum grupo configurado (crie ' + audit_scope.CONFIG_REL + ')')
        return 0
    if suggested:
        print('grupos SUGERIDOS (o plugin não tem config.json com grupos); '
              '--save-groups grava como config.json e fixa os nomes')
    assigned, unassigned = audit_scope.assign_groups(scan_files, groups)
    for name, entries in assigned.items():
        closed = (' — segurança encerrada (2 rodadas completas sem nada acima de low)'
                  if plugin_dir and audit_focus.is_closed(plugin_dir, name) else '')
        print(f'  {name}: {len(entries)} arquivos, {sum(e["lines"] for e in entries)} linhas'
              + closed)
    if unassigned:
        print(f'  sem grupo: {len(unassigned)} arquivos, '
              f'{sum(e["lines"] for e in unassigned)} linhas (não entram em nenhum --only de grupo)')
        for entry in unassigned[:10]:
            print(f'    {entry["rel"]}')
    return 0


def focus_grades(confirmed, focus):
    """(grade, reason, security_grade) for a run of this focus.

    all       every type graded together; the security grade counts only the security findings.
    security  one grade, from the security findings.
    quality   the grade covers the non-security findings; the security grade is None unless the run
              happened to find a vulnerability (security is not what this run assessed).
    """
    security, others = audit_focus.split_by_security(confirmed)
    if focus == 'security':
        grade, reason = compute_grade(security)
        return grade, reason, grade
    if focus == 'quality':
        grade, reason = compute_grade(others)
        return grade, reason, (compute_grade(security)[0] if security else None)
    grade, reason = compute_grade(confirmed)
    return grade, reason, compute_grade(security)[0]


def compute_grade(findings):
    """Grade dominated by the worst finding, not by a sum of penalties.

    An additive score misrepresents a review: eight low-severity hygiene gaps are not
    "worse" than one stored XSS, yet any penalty-sum model says exactly that. So the worst
    severity present sets a ceiling, and only the count of low findings refines it.

    Every finding type counts. Calibrated (2026-10-02) on a sample of 67 graded public
    plugin reviews (Apr-Oct 2026), grade by (medium, low) counts:
      - A+ (5): zero low and zero medium, with at most one info.
      - A (50): 1-4 low in 48 of them; 5 low twice; 7 low once.
      - B+ (10): one medium in 7 (with 2-7 low); no medium but 5 low (twice) or 8 low (twice).
      - B (2): two medium (tool_mutrain), or one code-quality medium + 5 low
        (local_oc_seasonal_animations, which the review says was held down by that bug).
    So: any low caps at A; 1-4 low is always A; 5-7 low is a coin toss between A and B+
    (identical count tuples got both grades), resolved here as A with a warning in the
    reason; 8+ low is always B+. One medium is B+ (7 of 8 cases); two are B.

    No public review in the sample has a high or critical finding. Those ceilings come from
    private reviews of the author's own plugins: 1 high + 1 medium + 1 low + 1 info -> D
    (filter_playerhud 2026-08-02); 1 high + 3 medium + 4 low -> C (block_playerhud
    2026-04-29). The sample's grades are not a pure function of the counts — the 5-7 low band
    proves it — so a label-only formula is an approximation at the boundaries.
    """
    counts = severity_counts(findings)
    if counts['critical']:
        return 'F', 'achado crítico presente'
    if counts['high']:
        return 'D', 'achado de severidade alta presente'
    if counts['medium'] >= 2:
        return 'B', f'{counts["medium"]} achados de severidade média'
    if counts['medium']:
        return 'B+', 'achado de severidade média presente'
    if counts['low'] >= 8:
        return 'B+', f'{counts["low"]} achados de severidade baixa'
    if counts['low'] >= 5:
        return 'A', (f'{counts["low"]} achados de severidade baixa — faixa de fronteira: com 5 a'
                     ' 7 lows a nota pode ficar entre A e B+')
    if counts['low']:
        return 'A', f'{counts["low"]} achado(s) de severidade baixa'
    if counts['info']:
        return 'A+', 'só achados informativos, que não tiram o A+'
    return 'A+', 'nenhum achado'


def type_counts(findings):
    """{finding_type: {severity: count}} for the report's type-by-severity table."""
    table = {t: {s: 0 for s in SEVERITY_ORDER} for t in FINDING_TYPES}
    for finding in findings:
        ftype = finding.get('finding_type', 'security')
        severity = finding.get('severity', 'info')
        if ftype in table and severity in table[ftype]:
            table[ftype][severity] += 1
    return table


def phpstan_candidates(triaged):
    """PHPStan messages the triage judged real, as candidates for Phase D.

    A real bug (a setting read that does not exist, an always-false comparison) is a
    code-quality finding that counts against the grade, so a triaged real
    bug can no longer live only in a side table. Each one goes through the same verification
    as the AI scan's candidates; the table in the report stays as the raw triage record.
    """
    candidates = []
    for msg in triaged:
        verdict = msg.get('verdict')
        if verdict not in ('real_bug', 'security_relevant'):
            continue
        security = verdict == 'security_relevant'
        candidates.append({
            'title': f'PHPStan: {msg.get("message", "")[:90]}',
            'finding_type': 'security' if security else 'code_quality',
            'severity': 'low',
            'category': 'insecure_config_management' if security else 'robustness',
            'rule_id': f'PHPStan {msg.get("identifier") or ""}'.strip(),
            'file': msg.get('file'),
            'line': msg.get('line'),
            'extra_locations': [],
            'description': f'{msg.get("message", "")}\n\nTriagem: {msg.get("reason", "")}',
            'exploitable_by': '',
            'impact': '',
            'mitigations': '',
            'recommendation': '',
            'source': 'phpstan',
        })
    return candidates


def _render_finding(add, index, finding):
    """One finding, in the order a reader needs it: what, where, why, proof, fix."""
    severity = finding.get('severity', 'info')
    ftype = finding.get('finding_type', 'security')
    add(f'### {index}. {finding.get("title", "(sem título)")}')
    add('')
    add('| | |')
    add('|---|---|')
    add(f'| **Severidade** | `{severity}` |')
    add(f'| **Tipo** | {FINDING_TYPE_LABELS.get(ftype, ftype)} |')
    add(f'| **Categoria** | `{finding.get("category", "?")}` |')
    add(f'| **Regra** | `{finding.get("rule_id", "?")}` |')
    if finding.get('exploitable_by'):
        label = 'Explorável por' if ftype == 'security' else 'Quando aparece'
        add(f'| **{label}** | {finding["exploitable_by"]} |')
    source = {'static': 'checagem determinística', 'phpstan': 'PHPStan'}.get(
        finding.get('source'))
    if source:
        add(f'| **Origem** | {source} |')
    add('')

    add('**Local afetado**')
    add('')
    add(f'1. `{finding.get("file")}:{finding.get("line")}`')
    extras = [e for e in (finding.get('extra_locations') or []) if isinstance(e, dict)]
    for offset, extra in enumerate(extras, start=2):
        add(f'{offset}. `{extra.get("file")}:{extra.get("line")}`')
    add('')

    if finding.get('dedup_note'):
        add(f'> **Consolidado**: a varredura relatou este achado mais de uma vez, de ângulos'
            f' de código diferentes. {finding["dedup_note"]}')
        add('')

    snippet = finding.get('snippet')
    if snippet and snippet.get('code'):
        add('**Código**')
        add('')
        add(f'```{snippet.get("lang", "")}')
        add(snippet['code'])
        add('```')
        add('')
    for extra in extras:
        extra_snippet = extra.get('snippet')
        if extra_snippet and extra_snippet.get('code'):
            add(f'`{extra.get("file")}:{extra.get("line")}`')
            add('')
            add(f'```{extra_snippet.get("lang", "")}')
            add(extra_snippet['code'])
            add('```')
            add('')

    if finding.get('description'):
        add('**Descrição**')
        add('')
        add(finding['description'])
        add('')
    if finding.get('impact'):
        add('**Avaliação de impacto**')
        add('')
        add(finding['impact'])
        add('')
    if finding.get('mitigations'):
        add('**Mitigações já presentes**')
        add('')
        add(finding['mitigations'])
        add('')
    if finding.get('poc'):
        add('**Prova de conceito**' if ftype == 'security' else '**Cenário de falha**')
        add('')
        add(finding['poc'])
        add('')
    if finding.get('recommendation'):
        add('**Correção recomendada**')
        add('')
        add(finding['recommendation'])
        add('')
    if finding.get('sweep_pattern'):
        add('**Padrão para varrer**')
        add('')
        add(finding['sweep_pattern'])
        add('')


SWEEP_INSTRUCTIONS = (
    'Instrução para quem for corrigir este relatório (pessoa ou assistente numa sessão): antes de '
    'dar um achado por fechado, procure o **Padrão para varrer** dele no restante do plugin e nos '
    'outros plugins do ecossistema que tenham a mesma estrutura, e compare com o que o core do '
    'Moodle faz no mesmo caso. Um achado costuma ser um exemplar de uma família: corrigir só o '
    'exemplar faz o vizinho aparecer na próxima rodada. Corrija a família inteira no mesmo '
    'trabalho, com um teste que falhe sem a correção, e registre quais irmãos foram achados.')


def sweep_section(ordered, add):
    """Closing section that tells the reader to sweep for the siblings of each finding.

    `ordered` is the list in the order the findings are numbered in the report, so the numbers
    here match the "### N." headings above.
    """
    patterns = [f for f in ordered if f.get('sweep_pattern')]
    if not patterns:
        return
    add('## Varredura de irmãos')
    add('')
    add(SWEEP_INSTRUCTIONS)
    add('')
    for number, finding in enumerate(ordered, 1):
        if finding.get('sweep_pattern'):
            add(f'{number}. **{finding["title"]}**: {finding["sweep_pattern"]}')
    add('')


FOCUS_GRADE_NOTE = {
    'all': '**Os quatro tipos contam**: um único `low` de qualidade de código já limita a nota a `A`.',
    'security': 'Esta nota é **só de segurança**: qualidade, conformidade e boa prática ficam para uma '
                'rodada `--focus quality` e não entram aqui.',
    'quality': 'Esta nota é **só de qualidade, conformidade e boa prática**: a segurança tem nota '
               'própria, de uma rodada `--focus security`.',
}


def focus_types(focus, confirmed):
    """The finding types shown in the type-by-severity table of a run of this focus."""
    if focus == 'security':
        return ['security']
    if focus == 'quality':
        found_security = any(f.get('finding_type', 'security') == 'security' for f in confirmed)
        return [t for t in FINDING_TYPES if t != 'security' or found_security]
    return list(FINDING_TYPES)


def focus_notes(ctx):
    """Lines under the grade that say what this run assessed and what it did not."""
    focus = ctx.get('focus', 'all')
    notes = []
    if focus == 'security':
        notes.append('> **Foco: segurança.** Qualidade, conformidade e boa prática não foram avaliadas'
                     ' nesta rodada (use `--focus quality`).')
        if ctx.get('out_of_focus'):
            notes.append(f'> {len(ctx["out_of_focus"])} achado(s) verificado(s) se mostraram de '
                         'qualidade, não de segurança, e ficaram fora desta nota.')
    elif focus == 'quality':
        notes.append('> **Foco: qualidade.** A segurança não foi avaliada nesta rodada (use '
                     '`--focus security`).')
        seen = [f for f in ctx.get('confirmed', []) if f.get('finding_type', 'security') == 'security']
        if seen and ctx.get('security_grade'):
            notes.append(f'{len(seen)} vulnerabilidade(s) apareceram durante a leitura e constam nos '
                         f'achados; nota só dos achados de segurança vistos: **{ctx["security_grade"]}**')
    elif ctx.get('security_grade'):
        notes.append(f'Nota contando só os achados de segurança: **{ctx["security_grade"]}**')
    return notes


def render_report(ctx):
    """Assemble the Markdown report, ordered the way a code review is normally read."""
    inv, confirmed, refuted = ctx['inventory'], ctx['confirmed'], ctx['refuted']
    narrative = ctx.get('narrative') or {}
    counts = severity_counts(confirmed)
    grade, grade_reason = ctx['grade'], ctx.get('grade_reason', '')
    version = ctx['version']

    out = []
    add = out.append

    add(f'# Relatório de auditoria — {ctx["franken"]}')
    add('')
    if narrative.get('purpose'):
        add(f'*{narrative["purpose"]}*')
        add('')

    # ---- Nota geral -------------------------------------------------------
    add('## Nota geral')
    add('')
    add(f'# {grade}')
    add('')
    if ctx.get('scope_note'):
        add(f'> **{ctx["scope_note"][0].upper()}{ctx["scope_note"][1:]}.** A nota vale só para esses'
            ' arquivos, não para o plugin inteiro.')
        add('')
    if ctx.get('incomplete'):
        add('> **Auditoria inconclusiva.** A tabela abaixo mostra só o que foi confirmado antes'
            ' da interrupção; a ausência de achados não significa que o plugin esteja limpo.')
        add('')
    if grade_reason:
        add(f'*{grade_reason}*')
        add('')
    focus = ctx.get('focus', 'all')
    for line in focus_notes(ctx):
        add(line)
        add('')
    table = type_counts(confirmed)
    add('| Tipo | ' + ' | '.join(SEVERITY_ORDER) + ' |')
    add('|---|' + '---|' * len(SEVERITY_ORDER))
    for ftype in focus_types(focus, confirmed):
        cells = [f'**{table[ftype][sev]}**' if table[ftype][sev] else '0'
                 for sev in SEVERITY_ORDER]
        add(f'| {FINDING_TYPE_LABELS[ftype]} | ' + ' | '.join(cells) + ' |')
    totals = [f'**{counts[sev]}**' if counts[sev] else '0' for sev in SEVERITY_ORDER]
    add('| **total** | ' + ' | '.join(totals) + ' |')
    add('')
    add('> A nota é **dominada pelo pior achado**, não por soma de penalidades: um `critical`'
        ' resulta em `F`, um `high` em `D`, dois `medium` em `B`, um `medium` em `B+`; só de'
        ' `low` a nota é `A` (até 7, com 5 a 7 sendo fronteira) ou `B+` (8 ou mais); sem `low`,'
        ' `A+` — achados `info` não tiram o A+. ' + FOCUS_GRADE_NOTE.get(focus, FOCUS_GRADE_NOTE['all']))
    add('')

    # ---- Sumário executivo ------------------------------------------------
    if narrative.get('executive_summary'):
        add('## Sumário executivo')
        add('')
        add(narrative['executive_summary'])
        add('')

    # ---- Metodologia ------------------------------------------------------
    add('## Metodologia')
    add('')
    add('**Escopo analisado**')
    add('')
    add(f'- **{inv["files_scanned"]} arquivos · {inv["lines_scanned"]} linhas** lidos a fundo')
    if 'tests_scanned' in inv:
        add('- Testes (`tests/`): ' + ('lidos a fundo (`--with-tests`)' if inv['tests_scanned']
                                      else 'só contados, não lidos (rode com `--with-tests`'
                                           ' para incluí-los)'))
    if version.get('release'):
        add(f'- Versão do plugin: {version.get("release")} (`{version.get("version", "?")}`)')
    if version.get('requires'):
        add(f'- Requer Moodle: `{version["requires"]}`')
    if ctx.get('provider'):
        label = PROVIDER_LABELS.get(ctx['provider'], ctx['provider'])
        model_info = f' (`{ctx["model"]}`)' if ctx.get('model') else ''
        add(f'- IA: {label}{model_info}')
    add(f'- Data da auditoria: {date.today().isoformat()}')
    add('')
    if narrative.get('methodology'):
        add('**O que foi examinado**')
        add('')
        add(narrative['methodology'])
        add('')

    add('**Inventário do plugin**' if ctx.get('focus') == 'quality' else '**Superfície de ataque**')
    add('')
    add('| Item | Quantidade |')
    add('|---|---|')
    add(f'| Entry points (chamam `config.php`) | {len(inv["entry_points"])} |')
    add(f'| Web services (`classes/external/`) | {len(inv["external_ws"])} |')
    add(f'| Arquivos em `tests/` (testes, fixtures, geradores, contextos Behat) | {inv["tests_dir_files"]} |')
    add('')

    add('**Evidências de rigor**')
    add('')

    def check(flag):
        return '✅' if flag else '—'

    add(f'- {check(inv["has_privacy"])} Privacy API implementada')
    add(f'- {check(inv["has_access"])} Capabilities declaradas (`db/access.php`)')
    add(f'- {check(inv["has_backup"])} Backup/restore (`backup/moodle2/`)')
    add(f'- {check(inv["phpunit_tests"] > 0)} Testes PHPUnit ({inv["phpunit_tests"]} arquivos `*_test.php`)')
    add(f'- {check(inv["behat_features"] > 0)} Testes Behat ({inv["behat_features"]} features)')
    add('')

    add('**Dependências de terceiro**')
    add('')
    if ctx['libs']:
        add('| Biblioteca | Versão | Local |')
        add('|---|---|---|')
        for lib in ctx['libs']:
            add(f'| {lib["name"]} | `{lib["version"]}` | `{lib["location"]}` |')
        add('')
        add('> Biblioteca embarcada em versão antiga é superfície de CVE. Confira as versões'
            ' acima contra o upstream — nenhuma ferramenta local faz isso automaticamente.')
    else:
        add('Nenhuma biblioteca de terceiro empacotada.')
    add('')

    # ---- Achados ----------------------------------------------------------
    add('## Achados')
    add('')
    ordered = sorted(confirmed, key=lambda f: (
        SEVERITY_ORDER.index(f.get('severity', 'info')),
        FINDING_TYPES.index(f.get('finding_type', 'security'))))
    if not confirmed:
        add('Nenhum achado confirmado.')
        add('')
    else:
        for index, finding in enumerate(ordered, 1):
            _render_finding(add, index, finding)

    # ---- Pontos fortes ----------------------------------------------------
    strengths = [s for s in (narrative.get('strengths') or []) if isinstance(s, dict)]
    if strengths:
        add('## Pontos fortes')
        add('')
        add('Práticas verificadas no código durante a auditoria.')
        add('')
        for index, item in enumerate(strengths, 1):
            add(f'{index}. **{item.get("title", "")}** — {item.get("detail", "")}')
        add('')

    # ---- Bugs de código ---------------------------------------------------
    real_bugs = [m for m in ctx['phpstan']
                 if m.get('verdict') in ('real_bug', 'security_relevant')]
    add('## Bugs de código (PHPStan triado)')
    add('')
    add('Registro bruto da triagem: mensagens do PHPStan que a IA julgou bug real. Cada uma'
        ' também passou pela verificação da Fase D; as confirmadas aparecem em **Achados**,'
        ' com origem "PHPStan", e contam para a nota como qualidade de código. O ruído de'
        ' idioma Moodle foi descartado.')
    add('')
    if not real_bugs:
        add('Nenhum bug real após triagem.')
        add('')
    else:
        add('| Arquivo:linha | Veredito | Mensagem |')
        add('|---|---|---|')
        for msg in real_bugs:
            text = msg['message'].replace('|', '\\|')[:110]
            add(f'| `{msg["file"]}:{msg["line"]}` | `{msg["verdict"]}` | {text} |')
        add('')
    noise = len(ctx['phpstan']) - len(real_bugs)
    if noise:
        add(f'*{noise} mensagem(ns) classificada(s) como idioma normal de Moodle e'
            ' omitida(s).*')
        add('')

    # ---- Achados de performance ---------------------------------------------
    quality_findings = ctx.get('quality_findings') or []
    if quality_findings:
        add('## Achados de performance (formato antigo)')
        add('')
        add('Relatório gerado antes dos quatro tipos de achado: estas observações de N+1 não'
            ' passaram pela verificação nem entram na nota. Numa auditoria nova, viram achados'
            ' de boa prática verificados.')
        add('')
        for index, finding in enumerate(quality_findings, 1):
            _render_finding(add, index, finding)

    # ---- Sem verificar ----------------------------------------------------
    if ctx.get('unverified'):
        add('## Candidatos sem verificação')
        add('')
        add('A varredura apontou estes candidatos, mas a verificação não rodou (cota esgotada ou'
            ' falha de conexão). **Não foram descartados**: precisam ser verificados numa nova'
            ' execução, que reaproveita o cache.')
        add('')
        for finding in ctx['unverified']:
            add(f'- **{finding.get("title")}** (`{finding.get("file")}:'
                f'{finding.get("line")}`, {finding.get("severity")})')
        add('')

    # ---- Descartados ------------------------------------------------------
    if refuted:
        add('## Descartados na verificação')
        add('')
        add('Candidatos que **não** sobreviveram ao passe de verificação. Listados para'
            ' transparência e calibragem — não são achados.')
        add('')
        for finding in refuted:
            add(f'- **{finding.get("title")}** (`{finding.get("file")}:'
                f'{finding.get("line")}`) — {finding.get("verify_reason", "")}')
        add('')

    # ---- Conclusão --------------------------------------------------------
    if narrative.get('conclusion'):
        add('## Conclusão')
        add('')
        add(narrative['conclusion'])
        add('')

    sweep_section(ordered, add)

    add('---')
    add('')
    add('Gerado por `moodle-security-audit` — ferramentas determinísticas (PHPStan e'
        ' checagens de padrão) + revisão por IA, com passe de verificação. Catálogo de regras'
        ' em `security-rules.md`.')
    add('')
    return '\n'.join(out)


TRANSLATE_PROMPT = """Traduza para português do Brasil os campos de texto de cada item do array JSON
abaixo, que estão em inglês. Mantenha em inglês e sem alteração: nomes de função, classe, arquivo,
constante e coluna, trechos de código, comandos (grep e semelhantes), expressões regulares, URLs e
tudo o que estiver entre crases. Mantenha a numeração e a formatação (listas "1) 2)", crases,
quebras de linha). Não resuma e não acrescente nada.

Responda APENAS com um array JSON, com o mesmo "id" e as mesmas chaves de cada item.

Itens:
"""
TRANSLATE_BATCH = 6


def translate_findings(findings, plugin_dir, franken, model, fallback, use_cache):
    """Translate the finding fields that still read as English; returns how many fields changed.

    The scan cache keeps answers written before the language rule, so this is the safety net: it
    asks nothing when everything is already Portuguese, and a failure leaves the text as it was.
    """
    pending = audit_language.payload_for(findings)
    changed = 0
    for start in range(0, len(pending), TRANSLATE_BATCH):
        payload = json.dumps(pending[start:start + TRANSLATE_BATCH], ensure_ascii=False, indent=2)

        def compute(payload=payload):
            try:
                text = call_claude(TRANSLATE_PROMPT + payload, plugin_dir, model, fallback, '',
                                   allow_tools=False)
                data = extract_json(text)
                return data if isinstance(data, list) else []
            except Exception as exc:
                print(f'  aviso: tradução falhou ({exc})', file=sys.stderr)
                raise Uncached([])

        result = cached(CACHE_DIR, franken, 'translate',
                        hash_key(PROMPT_VERSION, 'translate', payload), use_cache, compute)
        changed += audit_language.apply_translations(findings, result)
    return changed


NARRATIVE_PROMPT = """Escreva as seções narrativas do relatório de uma auditoria de plugin Moodle
que cobre segurança, qualidade de código, conformidade (Privacy API) e boas práticas. Você
pode ler o código para embasar o que afirmar — não invente nada.

Tudo em português do Brasil. Factual, sem elogio vazio e sem marketing.

Responda APENAS com JSON:
{
  "purpose": "1-2 frases dizendo o que o plugin faz (contexto para quem lê o relatório)",
  "executive_summary": "3-5 frases: postura geral de segurança, o que os achados de cada tipo \
significam na prática e o que NÃO foi encontrado. Se não houver achado grave, diga com \
clareza. Se a nota geral for menor que a nota só de segurança, explique que a diferença vem \
de achados de qualidade, conformidade ou boa prática.",
  "methodology": "2-3 frases descrevendo concretamente o que foi examinado — cite os \
diretórios e tipos de arquivo reais deste plugin (entry points, classes/external/, \
templates, AMD...).",
  "strengths": [
    {"title": "Nome curto da prática defensiva",
     "detail": "o que o plugin faz de certo, citando função/arquivo concreto"}
  ],
  "conclusion": "1-2 frases de fechamento."
}

De 3 a 8 itens em "strengths", só o que você realmente verificou no código (escopo por
instância, sesskey, locks, validação de URL, allow-list em ORDER BY, privacy provider,
backup/restore, testes...). Se não verificou, não liste. Não liste como ponto forte uma
defesa que o catálogo diz ser insuficiente sozinha: validação de URL só conta se o destino
validado for o contatado (L3-SSRF-1 — sem redirect, IP fixado, falha fechada), e a existência
de um teste não prova que a defesa está certa. Um comentário ou docblock do plugin não é
verificação: se o ponto forte depende do que o core faz ("o core já dispara o evento", "o core
escapa"), confira no código do core antes de listar. Não cite um helper como defesa de saída
quando o próprio docblock dele restringe os destinos ("não é seguro para HTML") sem ter
conferido todo destino a que o retorno chega (exports com \\core\\dataformat incluídos).

Dados da auditoria:
"""


# What the prose may claim depends on what the run looked at: a quality run says nothing about
# security (the report header already says it was not evaluated), and a security run says
# nothing about quality.
NARRATIVE_FOCUS_RULE = {
    'quality': """FOCO DESTA RODADA: qualidade de código, conformidade e boas práticas. A segurança
NÃO foi avaliada. Não afirme, nem sugira, que não há achado de segurança ou que o plugin é
seguro; não cite ausência de XSS, SQL injection, acesso indevido ou falha de isolamento. Onde
o modelo abaixo pede "postura de segurança", descreva a postura de qualidade. Em "strengths"
liste só boas práticas de qualidade e conformidade que você verificou (testes, estrutura e
tipagem, backup/restore, Privacy API, i18n, tratamento de erros), nunca defesas de segurança
como sesskey, escopo por instância ou validação de URL, nem na conclusão. Diga, em uma frase,
que a segurança tem nota e rodada próprias.

""",
    'security': """FOCO DESTA RODADA: segurança. Qualidade de código, conformidade e boas práticas NÃO
foram avaliadas. Não comente a qualidade do código nem afirme que ela está boa ou ruim; em
"strengths" liste só defesas de segurança.

""",
}


def generate_narrative(ctx, plugin_dir, model, fallback, rules):
    """Executive summary, methodology, strengths and conclusion — the prose sections."""
    focus = ctx.get('focus', 'all')
    payload = json.dumps({
        'component': ctx['franken'],
        'focus': focus,
        'inventory': ctx['inventory'],
        'findings': [{k: f.get(k) for k in ('title', 'finding_type', 'severity', 'category',
                                            'file')}
                     for f in ctx['confirmed']],
        'grade': ctx['grade'],
        'security_grade': ctx.get('security_grade'),
    }, ensure_ascii=False, indent=2)
    try:
        text = call_claude(NARRATIVE_FOCUS_RULE.get(focus, '') + NARRATIVE_PROMPT + payload,
                           plugin_dir, model, fallback,
                           rules, allow_tools=True)
        data = extract_json(text)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        print(f'  aviso: narrativa falhou ({exc})', file=sys.stderr)
        return {}


# --------------------------------------------------------------------------- #
#  main                                                                        #
# --------------------------------------------------------------------------- #

def append_usage_history(franken, stem, run_usage):
    """One JSON line per run, kept beside the cache so runs can be compared over time
    (e.g. before/after a model change) without having kept every report's --json."""
    path = CACHE_DIR / franken / 'usage-history.jsonl'
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps({'run': stem, **run_usage}, ensure_ascii=False) + '\n')
    except OSError:
        pass


def main():
    global CACHE_DIR
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plugin_dir')
    parser.add_argument('--provider', choices=PROVIDERS, default='claude',
                        help='provedor de IA: claude (padrão, CLI claude) ou gemini (CLI agy)')
    parser.add_argument('--model', default=None)
    parser.add_argument('--fallback-model', default=None)
    parser.add_argument('--phpstan-level', type=int, default=6)
    parser.add_argument('--no-phpstan', action='store_true',
                        help='pula a fase A (PHPStan + triagem) inteiramente')
    # 10k lines is roughly 130k tokens of code — comfortably inside the context window, and
    # 3x fewer calls than the original 3.5k. Each call re-pays the system prompt, so small
    # batches were spending quota on overhead rather than on analysis.
    parser.add_argument('--batch-lines', type=int, default=10000)
    parser.add_argument('--jobs', type=int, default=5)
    parser.add_argument('--with-moodlecheck', action='store_true')
    parser.add_argument('--no-verify', action='store_true')
    parser.add_argument('--with-tests', action='store_true',
                        help='lê também tests/ a fundo (custa mais cota)')
    parser.add_argument('--only', nargs='+', metavar='GRUPO_OU_CAMINHO', default=None,
                        help='lê só estes grupos (de .plans/security-audit/config.json) ou '
                             'caminhos do plugin')
    parser.add_argument('--since', metavar='REF', default=None,
                        help='lê só os arquivos alterados desde esta tag, branch ou commit '
                             '(inclui o que ainda não foi commitado)')
    parser.add_argument('--save-groups', action='store_true',
                        help='grava os grupos sugeridos em .plans/security-audit/config.json e sai')
    parser.add_argument('--list-groups', action='store_true',
                        help='mostra os grupos do plugin com arquivos e linhas, e sai')
    parser.add_argument('--focus', choices=audit_focus.FOCI, default='all',
                        help='security: só vulnerabilidades, com nota própria; quality: qualidade, '
                             'conformidade e boa prática, lendo por padrão só o que mudou desde '
                             'a última tag; all (padrão): os dois juntos')
    parser.add_argument('--full', action='store_true',
                        help='no foco quality, lê o plugin inteiro em vez do que mudou desde a '
                             'última tag')
    parser.add_argument('--no-cache', action='store_true')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--from-json', default=None,
                        help='re-renderiza o relatório de um JSON já gerado, sem refazer '
                             'a análise (para iterar o modelo do relatório sem gastar cota)')
    args = parser.parse_args()

    default_model, default_fallback = DEFAULT_MODELS[args.provider]
    if args.model is None:
        args.model = default_model
    if args.fallback_model is None:
        args.fallback_model = default_fallback
    set_provider(args.provider)
    if args.provider == 'gemini':
        CACHE_DIR = Path.home() / '.moodle-security-audit-cache-gemini'

    plugin_dir = Path(args.plugin_dir).resolve()
    if not plugin_dir.is_dir():
        print(f'erro: {plugin_dir} não existe', file=sys.stderr)
        return 1

    if find_cli_binary(args.provider) is None:
        bin_name = 'agy' if args.provider == 'gemini' else 'claude'
        print(f'erro: binário "{bin_name}" não encontrado no PATH', file=sys.stderr)
        return 1

    rules = RULES_FILE.read_text(encoding='utf-8') if RULES_FILE.is_file() else ''
    if not rules:
        print(f'erro: catálogo de regras ausente em {RULES_FILE}', file=sys.stderr)
        return 1

    if args.from_json:
        source = Path(args.from_json)
        if not source.is_file():
            print(f'erro: {source} não existe', file=sys.stderr)
            return 1
        ctx = json.loads(source.read_text(encoding='utf-8'))
        # Snippets are re-extracted from disk so the report always matches the current file.
        ctx['confirmed'] = attach_snippets(
            [normalize_finding(f) for f in ctx.get('confirmed', [])], plugin_dir)
        # JSON from before the four finding types kept N+1 observations apart, unverified
        # and outside the grade; they are still rendered in their own section, and the grade
        # is recomputed so an old JSON re-rendered today follows today's grading rule.
        ctx['quality_findings'] = attach_snippets(ctx.get('quality_findings', []), plugin_dir)
        (ctx['grade'], ctx['grade_reason'],
         ctx['security_grade']) = focus_grades(ctx['confirmed'], ctx.get('focus', 'all'))
        if ctx.get('incomplete'):
            ctx['grade'] = ctx['security_grade'] = INCONCLUSIVE_GRADE
            ctx['grade_reason'] = incomplete_reason(ctx['incomplete'])
        waiting = sum(1 for f in ctx['confirmed'] if audit_language.needs_translation(f))
        if waiting:
            print(f'traduzindo {waiting} achado(s) que estão em inglês no JSON...')
            translate_findings(ctx['confirmed'], plugin_dir, ctx.get('franken', plugin_dir.name),
                               args.model, args.fallback_model, True)
            source.write_text(json.dumps(ctx, ensure_ascii=False, indent=2), encoding='utf-8')
        if not ctx.get('narrative'):
            print('narrativa ausente no JSON — gerando (1 chamada)...')
            ctx['narrative'] = generate_narrative(ctx, plugin_dir, args.model,
                                                  args.fallback_model, rules)
            source.write_text(json.dumps(ctx, ensure_ascii=False, indent=2),
                              encoding='utf-8')
        report_dir = ensure_report_dir(plugin_dir)
        out_path = report_dir / f'{source.stem}.md'
        out_path.write_text(render_report(ctx), encoding='utf-8')
        print(f'Relatório re-renderizado: {out_path}')
        return 0

    version = read_version_php(plugin_dir)
    franken = version.get('component') or plugin_dir.name
    use_cache = not args.no_cache

    try:
        config = audit_scope.load_config(plugin_dir)
    except ValueError as exc:
        print(f'erro: {exc}', file=sys.stderr)
        return 1
    # Naming a tests/ group or path in --only is itself the request to read tests/.
    # --list-groups shows every group, so it counts the tests groups too.
    groups, suggested = effective_groups(plugin_dir, config)
    if args.save_groups:
        try:
            audit_scope.save_groups(plugin_dir, groups)
        except ValueError as exc:
            print(f'erro: {exc}', file=sys.stderr)
            return 1
        print(f'{len(groups)} grupos gravados em {audit_scope.CONFIG_REL}')
        return 0
    named = list(groups) if args.list_groups else args.only
    with_tests = args.with_tests or audit_scope.targets_tests(named, groups, TESTS_DIR)
    scan_files, metadata_only = collect_files(plugin_dir, include_tests=with_tests)
    scan_files, ignored_files = audit_scope.apply_ignore(scan_files, config['ignore'])
    if not scan_files:
        print('erro: nenhum arquivo analisável encontrado', file=sys.stderr)
        return 1

    if args.list_groups:
        return print_groups(scan_files, ignored_files, groups, suggested, plugin_dir)

    # The attack-surface inventory describes the whole plugin even when the scan is narrowed.
    inventory = build_inventory(plugin_dir, scan_files, metadata_only)
    inventory['tests_scanned'] = with_tests

    if (args.focus == 'quality' and not args.full and not args.only and not args.since):
        tag = audit_scope.last_tag(plugin_dir)
        if tag:
            args.since = tag
            print(f'Foco qualidade: lendo só o que mudou desde {tag} (use --full para o plugin inteiro)')
    full_files = scan_files
    if args.only:
        scan_files = audit_scope.select_only(scan_files, args.only, groups)
    if args.since:
        try:
            changed = audit_scope.changed_since(plugin_dir, args.since)
        except ValueError as exc:
            print(f'erro: {exc}', file=sys.stderr)
            return 1
        scan_files = audit_scope.select_since(scan_files, changed)
    partial = len(scan_files) != len(full_files)
    if not scan_files:
        print('nada a analisar neste escopo (nenhum arquivo analisável corresponde)')
        return 0
    inventory['files_scanned'] = len(scan_files)
    inventory['lines_scanned'] = sum(e['lines'] for e in scan_files)
    scope_note = (audit_scope.describe(args.only, args.since, full_files, scan_files)
                  if partial else '')
    if ignored_files:
        inventory['ignored_files'] = len(ignored_files)
        inventory['ignored_lines'] = sum(e['lines'] for e in ignored_files)

    print(f'Auditando {franken} — {inventory["files_scanned"]} arquivos, '
          f'{inventory["lines_scanned"]} linhas '
          f'({PROVIDER_LABELS[args.provider]}: {args.model})')
    if scope_note:
        print(f'  {scope_note}')
    if ignored_files:
        print(f'  fora da leitura (config.json): {len(ignored_files)} arquivos, '
              f'{inventory["ignored_lines"]} linhas')
    if with_tests:
        print('  tests/ incluída na leitura (--with-tests ou grupo de testes em --only)')
    else:
        skipped = [e for e in metadata_only if e['rel'].startswith(TESTS_DIR + '/')]
        if skipped:
            extra = sum(e['lines'] for e in skipped)
            share = round(100 * extra / max(inventory['lines_scanned'], 1))
            print(f'  tests/ fora da leitura: {len(skipped)} arquivos, {extra} linhas '
                  f'(+{share}% de leitura com --with-tests)')
    print('')
    progress = ProgressWriter(PROGRESS_DIR / f'{franken}.json')
    clock = Clock(progress=progress)

    # Phase A
    if args.focus == 'security':
        clock.phase('A', 'PHPStan (pulado: foco em segurança)')
        phpstan_msgs, phpstan_err = [], None
        clock.done('0 mensagem(ns)')
    elif args.no_phpstan:
        clock.phase('A', 'PHPStan (pulado via --no-phpstan)')
        phpstan_msgs, phpstan_err = [], None
        clock.done('0 mensagem(ns)')
    else:
        clock.phase('A', f'PHPStan nível {args.phpstan_level}')
        phpstan_msgs, phpstan_err = run_phpstan(plugin_dir, args.phpstan_level)
        if phpstan_err:
            print(f'  aviso: {phpstan_err}', file=sys.stderr)
        if partial:
            # PHPStan always reads the whole plugin; only the messages from files in scope
            # are triaged and verified, or the narrowed run would pay for the rest anyway.
            in_scope = {e['rel'] for e in scan_files}
            phpstan_msgs = [m for m in phpstan_msgs if m.get('file') in in_scope]
        clock.done(f'{len(phpstan_msgs)} mensagem(ns) após filtro de ruído')
    static_candidates = run_static_checks(plugin_dir, scan_files, version)
    print(f'  {len(static_candidates)} candidato(s) das checagens determinísticas')
    probe_candidates, probe_notes = check_url_validators(plugin_dir, scan_files)
    for note in probe_notes:
        print(f'  validador executado: {note}')
    static_candidates += probe_candidates
    libs = check_thirdparty_libs(plugin_dir)
    if libs:
        print(f'  {len(libs)} biblioteca(s) de terceiro empacotada(s)')
    if args.with_moodlecheck:
        _, mc_err = run_moodlecheck(plugin_dir)
        if mc_err:
            print(f'  aviso: {mc_err}', file=sys.stderr)

    # Phase B
    triaged = []
    if phpstan_msgs:
        clock.phase('B', 'Triagem das mensagens do PHPStan')
        triaged = triage_phpstan(phpstan_msgs, plugin_dir, franken, args.model,
                                 args.fallback_model, rules, args.jobs, use_cache,
                                 clock=clock)
        real = sum(1 for m in triaged if m['verdict'] in ('real_bug', 'security_relevant'))
        clock.done(f'{real} bug(s) real(is), {len(triaged) - real} idioma Moodle')

    # Phase C
    batches = build_batches(scan_files, args.batch_lines)
    clock.phase('C', f'Varredura semântica em {len(batches)} lote(s)')
    failed_batches = []
    all_candidates = scan_batches(batches, plugin_dir, franken, args.model,
                                  args.fallback_model, rules, args.jobs, use_cache,
                                  clock=clock, failures=failed_batches, focus=args.focus)
    scan_count = len(all_candidates)
    # Every source feeds the same verification: the AI scan, the static checks (Phase A)
    # and the PHPStan messages the triage judged real (Phase B).
    candidates = [normalize_finding(dict(f, source=f.get('source', 'scan')))
                  for f in all_candidates if isinstance(f, dict)]
    candidates += [normalize_finding(f) for f in static_candidates]
    candidates += [normalize_finding(f) for f in phpstan_candidates(triaged)]
    candidates = audit_focus.keep_for_focus(candidates, args.focus)
    by_type = {t: sum(1 for f in candidates if f['finding_type'] == t) for t in FINDING_TYPES}
    clock.done(f'{scan_count} da varredura, {len(candidates)} no total — '
               + ', '.join(f'{n} {FINDING_TYPE_LABELS[t]}' for t, n in by_type.items() if n))

    # Phase D
    if candidates and not args.no_verify:
        clock.phase('D', f'Verificando {len(candidates)} candidato(s)')
        candidates = verify_findings(candidates, plugin_dir, franken, args.model,
                                     args.fallback_model, rules, args.jobs, use_cache,
                                     clock=clock)
        confirmed = [f for f in candidates if f.get('verdict') == 'confirmed']
        unverified = [f for f in candidates if f.get('verdict') == 'unverified']
        refuted = [f for f in candidates if f.get('verdict') not in ('confirmed', 'unverified')]
        clock.done(f'{len(confirmed)} confirmado(s), {len(refuted)} descartado(s)'
                   + (f', {len(unverified)} SEM VERIFICAR' if unverified else ''))
    else:
        confirmed, refuted, unverified = candidates, [], []

    out_of_focus = []
    if args.focus == 'security':
        confirmed, out_of_focus = audit_focus.split_by_security(confirmed)

    # Phase E
    if len(confirmed) > 1 and not quota.exhausted:
        clock.phase('E', f'Deduplicando {len(confirmed)} achado(s) confirmado(s)')
        before = len(confirmed)
        confirmed = dedupe_findings(confirmed, plugin_dir, franken, args.model,
                                    args.fallback_model, rules, use_cache, clock=clock)
        clock.done(f'{before - len(confirmed)} duplicata(s) consolidada(s)')

    # Phase F
    if confirmed and not quota.exhausted:
        waiting = sum(1 for f in confirmed if audit_language.needs_translation(f))
        if waiting:
            print(f'  traduzindo {waiting} achado(s) que vieram em inglês...')
            translate_findings(confirmed, plugin_dir, franken, args.model, args.fallback_model,
                               use_cache)
    confirmed = attach_snippets(confirmed, plugin_dir)
    grade, grade_reason, security_grade = focus_grades(confirmed, args.focus)
    ctx = {
        'franken': franken, 'version': version, 'inventory': inventory,
        'confirmed': confirmed, 'refuted': refuted, 'unverified': unverified,
        'phpstan': triaged,
        'libs': libs, 'grade': grade, 'grade_reason': grade_reason,
        'security_grade': security_grade, 'scope_note': scope_note,
        'focus': args.focus, 'out_of_focus': out_of_focus,
        'provider': args.provider, 'model': args.model,
    }
    # A scan that skipped batches or left candidates unverified has not examined the plugin:
    # grading it would turn "the quota ran out" into "no findings".
    incomplete = bool(failed_batches or unverified)
    if incomplete:
        ctx['incomplete'] = {
            'failed_batches': len(failed_batches), 'total_batches': len(batches),
            'unverified': len(unverified), 'quota': quota.exhausted,
            'reason': quota.reason,
        }
        ctx['grade'] = INCONCLUSIVE_GRADE
        ctx['grade_reason'] = incomplete_reason(ctx['incomplete'])
        ctx['security_grade'] = INCONCLUSIVE_GRADE
        grade = INCONCLUSIVE_GRADE
        grade_reason = ctx['grade_reason']
        security_grade = INCONCLUSIVE_GRADE
    clock.phase('F', 'Gerando relatório')
    if quota.exhausted:
        print('  cota esgotada: narrativa não gerada')
        ctx['narrative'] = {}
    else:
        ctx['narrative'] = generate_narrative(ctx, plugin_dir, args.model,
                                              args.fallback_model, rules)

    report_dir = ensure_report_dir(plugin_dir)
    # Includes the time, not just the date: two audits run the same day would otherwise
    # share a filename and the second write_text() would silently clobber the first.
    stem = f'{franken}-{date.today().isoformat()}-{time.strftime("%H%M%S")}'
    report_path = report_dir / f'{stem}.md'
    report_path.write_text(render_report(ctx), encoding='utf-8')
    ctx['usage'] = {'provider': args.provider, 'model': args.model,
                    'fallback_model': args.fallback_model,
                    'seconds': round(clock.total()), 'phases': usage.as_dict()}
    append_usage_history(franken, stem, ctx['usage'])
    if args.json:
        (report_dir / f'{stem}.json').write_text(
            json.dumps(ctx, ensure_ascii=False, indent=2), encoding='utf-8')

    counts = severity_counts(confirmed)
    if args.focus == 'security' and not incomplete and not args.since:
        audit_focus.record_run(plugin_dir, args.focus, args.only,
                               audit_focus.highest_severity(confirmed, SEVERITY_ORDER))
        if all(audit_focus.is_closed(plugin_dir, key)
               for key in audit_focus.scope_key(args.only)):
            print('')
            print('Escopo de segurança encerrado: as últimas '
                  f'{audit_focus.CLOSING_RUNS} rodadas completas não tiveram nada acima de low.')
    print('')
    print(f'Grade: {grade} — {grade_reason}'
          + (f'  (só segurança: {security_grade})' if args.focus == 'all' else f'  [foco: {args.focus}]'))
    print('  ' + ' · '.join(f'{s}: {counts[s]}' for s in SEVERITY_ORDER))
    print('')
    print(f'Relatório: {report_path}')
    print(f'Tempo total: {fmt_duration(clock.total())}')
    print('')
    print('Consumo por fase (custo eq. = preço de tabela da API, só para comparar):')
    for line in usage.summary_lines():
        print(line)
    clock.finish()
    if incomplete:
        print('')
        print('AUDITORIA INCONCLUSIVA: ' + ctx['grade_reason'])
        print('Os lotes e verificações concluídos ficaram em cache; rode de novo quando a cota '
              'renovar para completar só o que faltou.')
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
