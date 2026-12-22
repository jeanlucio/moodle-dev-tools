#!/usr/bin/env bash
# moodle-security-audit — auditoria de um plugin Moodle em quatro tipos de achado
# (segurança, qualidade de código, conformidade, boa prática): ferramentas determinísticas +
# revisão por IA, num relatório único.
#
# Complementa o pre-commit, que revisa DIFFS. Achado que exige ler o plugin inteiro e seguir
# cadeia de chamada entre arquivos (ex.: uma variável sanitizada com format_string() e a irmã
# ao lado crua) é invisível para revisão de diff — é esse buraco que esta ferramenta cobre.
#
# Roda contra a assinatura Claude Code (nunca API paga) e usa apenas ferramentas de LEITURA:
# é estruturalmente incapaz de alterar o plugin auditado.
#
# Uso:
#   moodle-security-audit <tipo/nome> [opções]
#
#   <tipo/nome>          : ex. filter/playerhud, blocks/playerhud (aceita o prefixo html/public/).
#   --provider P         : provedor de IA: claude (padrão) ou gemini (via CLI agy).
#   --model M            : modelo primário (padrão claude-opus-5-5 no Claude; gemini-4-neon-high no Gemini).
#   --fallback-model M   : usado se o primário falhar (padrão claude-opus-5-5 / gemini-4-carbon-high).
#   --phpstan-level N    : nível do PHPStan 0..9 (padrão 6). Alto de propósito: a triagem
#                          por IA é o que torna nível alto utilizável em Moodle.
#   --no-phpstan         : pula a fase A (PHPStan + triagem) inteiramente.
#   --batch-lines N      : orçamento de linhas por lote de varredura (padrão 10000).
#   --jobs N             : chamadas de IA em paralelo (padrão 5).
#   --only G [G...]      : lê só estes grupos (de <plugin>/.plans/security-audit/config.json)
#                          ou caminhos. Informe o plugin ANTES: ... blocks/playerhud --only A B
#   --focus F            : security (só vulnerabilidades, nota própria, sem PHPStan), quality
#                          (qualidade, conformidade e boa prática; lê por padrão só o que mudou
#                          desde a última tag) ou all (padrão: os dois juntos).
#   --full               : no foco quality, lê o plugin inteiro em vez do que mudou.
#   --since REF          : lê só os arquivos alterados desde esta tag/branch/commit
#                          (inclui o que não foi commitado). Combina com --only.
#   --list-groups        : mostra os grupos do plugin com arquivos e linhas, e sai. Plugin grande
#                          sem config.json ganha grupos sugeridos (mesmos nomes do playerhud).
#   --save-groups        : grava os grupos sugeridos em config.json (fixa os nomes) e sai.
#   --with-moodlecheck   : roda também o local_moodlecheck (PHPDoc; release, não segurança).
#   --no-verify          : pula o passe de verificação (mais rápido, mais falso positivo).
#   --with-tests         : lê também a pasta tests/ a fundo. Fica de fora por padrão porque
#                          custa mais cota (o início da rodada mostra quanto). Vale incluir
#                          quando houver cota: teste quebrado também conta como achado.
#   --no-cache           : ignora o cache de lotes.
#   --json               : grava também o relatório em JSON.
#   --from-json ARQ      : re-renderiza o relatório de um JSON já gerado, sem refazer a
#                          análise nem gastar cota (para ajustar o modelo do relatório).
#
# Relatório em <plugin>/.plans/security-audit/<frankenstyle>-<AAAA-MM-DD>-<HHMMSS>.md — junto do
# código que descreve. A pasta é criada se faltar e .plans/ garantidamente entra no
# .gitignore do plugin: um relatório que aponta linhas exploráveis não pode virar arquivo
# versionado num repo público.
# É ferramenta de bancada: NÃO vai no ZIP do Plugin Directory e NÃO altera o código-fonte.

set -euo pipefail

if [ -f ~/.moodle-dev-tools.env ]; then
    set -a
    source ~/.moodle-dev-tools.env
    set +a
fi

MOODLE="${MDT_MOODLE_PUBLIC:-/home/ubuntu/meu-moodle/html/public}"

PLUGIN=""
PROVIDER="claude"
PASSTHRU=()
while [ $# -gt 0 ]; do
    case "$1" in
        --provider)
            PROVIDER="${2:?--provider exige um valor}"
            PASSTHRU+=("$1" "$PROVIDER"); shift 2 ;;
        --model|--fallback-model|--phpstan-level|--batch-lines|--jobs|--from-json|--since|--focus)
            PASSTHRU+=("$1" "${2:?$1 exige um valor}"); shift 2 ;;
        --only)
            # Group names or paths, up to the next option. The plugin goes BEFORE --only.
            PASSTHRU+=("$1"); shift
            [ $# -gt 0 ] && [[ "$1" != -* ]] || { echo "erro: --only exige grupo(s) ou caminho(s)" >&2; exit 1; }
            while [ $# -gt 0 ] && [[ "$1" != -* ]]; do PASSTHRU+=("$1"); shift; done ;;
        --with-moodlecheck|--no-verify|--no-cache|--json|--no-phpstan|--with-tests|--list-groups|--save-groups|--full)
            PASSTHRU+=("$1"); shift ;;
        -h|--help) sed -n '2,50p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*) echo "erro: opção desconhecida '$1'" >&2; exit 1 ;;
        *) [ -n "$PLUGIN" ] && { echo "erro: informe um plugin só" >&2; exit 1; }; PLUGIN="$1"; shift ;;
    esac
done

if [ -z "$PLUGIN" ]; then
    echo "uso: moodle-security-audit <tipo/nome> [opções]" >&2
    echo "ex.: moodle-security-audit filter/playerhud" >&2
    exit 1
fi
PLUGIN="${PLUGIN#./}"; PLUGIN="${PLUGIN#html/public/}"; PLUGIN="${PLUGIN#public/}"; PLUGIN="${PLUGIN%/}"
PLUGIN_ABS="$MOODLE/$PLUGIN"

if [ ! -d "$PLUGIN_ABS" ]; then
    echo "erro: '$PLUGIN_ABS' não existe" >&2
    exit 1
fi

if [ "$PROVIDER" = "gemini" ]; then
    if ! command -v agy >/dev/null 2>&1 && [ ! -x "$HOME/.gemini/bin/agy" ]; then
        echo "erro: binário 'agy' não encontrado no PATH nem em ~/.gemini/bin/agy" >&2
        exit 1
    fi
elif ! command -v claude >/dev/null 2>&1; then
    echo "erro: binário 'claude' não encontrado no PATH" >&2
    echo "  instale com: npm install -g @anthropic-ai/claude-code" >&2
    exit 1
fi

# -u: sem buffer, para o progresso das fases aparecer em tempo real mesmo com a saída
# redirecionada para arquivo ou pipe (a auditoria leva minutos; progresso mudo é ruim).
python3 -u "$(dirname "$(readlink -f "$0")")/security_audit.py" "$PLUGIN_ABS" "${PASSTHRU[@]}"
