# Catálogo de regras — moodle-security-audit

Carregado no prompt de sistema de cada chamada de IA do `moodle-security-audit`.
Editar este arquivo é como se ajusta a auditoria — não há regra escondida no Python.

Quatro camadas. As três primeiras tratam de segurança, em ordem de autoridade; a quarta trata
de qualidade, conformidade e boas práticas. Todo achado cita `finding_type`, `category` e
`rule_id`.

### Tipos de achado (`finding_type`)

A nota conta os **quatro** tipos de achado, não só os de segurança. Na amostra de calibração
desta metodologia (67 revisões de plugins publicadas até 02/10/2026), dos 188 achados `low` só
25 eram de segurança — 123 eram de code quality, 25 de best practice e 15 de compliance. Uma
nota que contasse só segurança ignoraria a maior parte do que pesa. Um único `low` de qualquer
tipo já tira o A+; `info` não tira (os 5 A+ da amostra têm zero `low` e, no máximo, um
`info`).

| `finding_type` | O que é | `category` |
|---|---|---|
| `security` | Vulnerabilidade: alguém consegue algo que não deveria | Uma das 15 categorias oficiais da Camada 1 |
| `code_quality` | Defeito de funcionamento, robustez ou uso incorreto de API do core | Vocabulário da Camada 4 |
| `compliance` | Privacy API (GDPR) ou política do Plugin Directory descumprida | Vocabulário da Camada 4 |
| `best_practice` | Desvio de prática recomendada do Moodle sem defeito imediato | Vocabulário da Camada 4 |

Na dúvida entre `security` e outro tipo, a pergunta é: existe alguém (estudante, visitante,
outro professor) que ganha acesso, dado ou poder que não deveria? Se sim, `security`. Se o
pior desfecho é a funcionalidade quebrar, mostrar dado errado ou ficar frágil a mudança do
core, é um dos outros três.

---

## Camada 1 — Guia oficial do Moodle (autoritativa)

Fonte: https://moodledev.io/general/development/policies/security

### Vocabulário fechado de `category`

Todo achado com `finding_type: security` DEVE usar exatamente uma destas 15 categorias
oficiais:

| `category` | Nome oficial |
|---|---|
| `unauthenticated_access` | Unauthenticated access |
| `unauthorised_access` | Unauthorised access |
| `csrf` | Cross-site request forgery (XSRF) |
| `xss` | Cross-site scripting |
| `sql_injection` | SQL injection |
| `command_line_injection` | Command-line injection |
| `data_loss` | Data-loss |
| `confidential_info_leakage` | Confidential information leakage |
| `config_info_leakage` | Configuration information leakage |
| `session_fixation` | Session fixation |
| `dos` | Denial of service |
| `brute_forcing_login` | Brute-forcing login |
| `insecure_config_management` | Insecure configuration management |
| `buffer_overruns` | Buffer overruns and other platform weaknesses |
| `social_engineering` | Social engineering |

**Escopo de site (não de plugin).** `brute_forcing_login`, `insecure_config_management`,
`buffer_overruns` e `social_engineering` são majoritariamente responsabilidade do core e do
administrador do site. Só reporte nessas categorias se o plugin **implementar aquilo por
conta própria** (ex.: fluxo próprio de login/token, ou biblioteca de terceiro embarcada).
Nunca reporte "o plugin não protege contra brute force" para um plugin que não faz login.

### Regras verificáveis (do "Summary of the guidelines")

- **L1-AUTH-1** — Todo script deve chamar `require_login()` ou `require_course_login()` o mais
  perto possível do início. Pouquíssimas exceções.
- **L1-AUTH-2** — Área de curso protegida com o `$course` correto; área de módulo com
  `$course` **e `$cm`** corretos. Presença da chamada não basta: confira os argumentos.
- **L1-PERM-1** — `has_capability()`/`require_capability()` antes de exibir ou fazer qualquer
  coisa.
- **L1-PERM-2** — Capabilities anotadas com o **risco correto** em `db/access.php`
  (`RISK_XSS`, `RISK_PERSONAL`, `RISK_SPAM`, `RISK_DATALOSS`, `RISK_CONFIG`) e com `captype`
  coerente (`read` para quem só lê, `write` para quem altera). Fora de um caminho de
  exploração, é `finding_type: best_practice`, categoria `capability_definition`, e a
  severidade depende do que falta:
  - `low` — falta um `riskbitmask` que avisaria o admin de um risco real ao conceder a
    capability: dado pessoal de outros usuários sem `RISK_PERSONAL`, conteúdo publicado para
    outros sem `RISK_SPAM`, HTML gravado sem `RISK_XSS`. Caso de referência:
    `quiz_exportattemptscsv` (download de dado pessoal sem `RISK_PERSONAL`).
  - `info` — só o `captype` está trocado (`write` numa capability que só lê, ou o contrário),
    sem risco faltando. O `captype` não muda nenhuma checagem de permissão; serve para a
    interface de papéis, e o erro não tem cenário de falha.
    *(Calibração 2026-10-02: um `captype` trocado no `tool_courserating` tinha saído como
    `low` sem cenário de falha nenhum.)*
- **L1-PERM-3** — Restrição por grupos (`groups_*`) onde for aplicável.
- **L1-INPUT-1** — **Nunca** acessar `$_GET`, `$_POST`, `$_REQUEST`, `$_COOKIE` ou `$_SERVER`
  diretamente. Use `optional_param()`/`required_param()` com o `PARAM_*` adequado, moodleform
  com `setType()`, ou as APIs do core para dados do servidor (`getremoteaddr()`, `qualified_me()`,
  `$PAGE->url`). Sem caminho de exploração (o valor é só comparado, ou só lido para decidir um
  fluxo), é `finding_type: code_quality`, categoria `core_api_misuse`, `low`. Casos de referência:
  `tiny_fontcolor`, `tool_mucertify`, `tool_muprog` (duas vezes), `tool_muloginas`.
- **L1-INPUT-2** — Antes de agir sobre POST: `data_submitted() && confirm_sesskey()`.
- **L1-INPUT-3** — Passo de confirmação antes de destruir grande volume de dados.
- **L1-INPUT-4** — Dados de fontes externas (RSS, API, IA) limpos antes do uso.
- **L1-OUT-1** — `s()`/`p()` para texto puro; `format_string()` para texto curto com HTML
  mínimo (nomes de curso/atividade); `format_text()` para o resto.
- **L1-OUT-2** — `noclean` só quando a entrada exigir capability com `RISK_XSS`.
- **L1-SQL-1** — Sempre DML API com placeholders nomeados/posicionais. Nunca concatenar
  variável em SQL. Interpolação **sem** caminho de exploração (valor já tipado como inteiro,
  constante, nome de tabela vindo do próprio código) é `finding_type: code_quality`, categoria
  `core_api_misuse`, `low`. Casos de referência: `tool_mucertify`, `tool_muhome`,
  `tool_mutenancy`, `tool_mutrain`, `customfield_mutrain`, `local_listcoursefiles`,
  `tool_vault`. Não conta: `$insql` de `get_in_or_equal()`, o
  fragmento de `get_enrolled_sql()`/`sql_like()`/`sql_concat()`, e coluna de `ORDER BY` já
  validada contra uma allow-list — são a forma correta da API.

---

## Camada 2 — Regras específicas de plugin

Derivadas de incidentes reais neste ecossistema (`~/.claude/CLAUDE.md`). Mais específicas que
o guia oficial — quando as duas falarem do mesmo assunto, esta prevalece por ser mais estrita.

- **L2-ISO-1** — `get_record`/`get_records` que recebe ID externo (URL, form, web service)
  DEVE filtrar também por `instanceid`/`contextid`/`courseid` já validado pela checagem de
  capability. Nunca operar por PK isolada. *(Caso de referência: `block_playerhud`.)*
- **L2-ISO-2** — Web service: confirmar que a entidade pertence ao contexto informado antes
  de qualquer efeito colateral. Regra de negócio validada na UI deve ser revalidada no
  servidor.
- **L2-AUTHZ-1** — O mesmo dado sensível (nomes de colegas, quem pertence a qual grupo, lista
  de usuários, notas, e-mails) exposto por mais de um caminho precisa da **mesma** decisão de
  acesso em todos eles. Se o plugin protege o dado com uma capability num caminho (ex.:
  seletor de convites atrás de `moodle/course:viewparticipants`), procure todo outro caminho
  que entrega o mesmo dado — outra view, o web service do app móvel, um atributo `data-*` no
  template, um export, um fragment — e confira se aplica o mesmo bloqueio ou uma exceção
  explícita e justificada (ex.: "o próprio grupo do usuário"). Um bloqueio presente num
  caminho e ausente no irmão é achado `security`, categoria `confidential_info_leakage`, mesmo
  que o bloqueio existente seja elogiável. Confira também os papéis que recebem a capability
  de entrada em `db/access.php`: `guest` com `CAP_ALLOW` costuma ser quem passa pelo caminho
  desprotegido. Severidade costuma ser `low` quando o dado é só nome de colega de curso.
  *(Caso de referência: `mod_playergroup`, 2026-10-02 — modal "Ver integrantes" sem o
  bloqueio que o seletor de convites tinha; uma auditoria anterior leu os dois trechos e
  listou o bloqueio como ponto forte, sem ligar um ao outro.)*
- **L2-XSS-1** — Triple-mustache `{{{valor}}}` é reservado a markup confiável **e estático**.
  Campo armazenado — entrada de usuário, config de admin, e **especialmente conteúdo gerado
  por IA** — usa `{{valor}}` e é sanitizado na escrita (`strip_tags()`/`clean_param()`). Se o
  mesmo campo aparece em mais de uma view, audite **todas**: o bug clássico é uma view irmã
  ficar para trás. *(Pega o achado PH-1.)*
- **L2-XSS-2** — Vários valores escapados individualmente (cada um já com `s()` ou tipado
  como inteiro) e concatenados à mão numa única string de atributos `data-*`, emitida via
  `{{{valor}}}` num template, **não é achado de segurança quando cada valor já está
  escapado corretamente** — mas é achado de boa prática: o sink
  triple-mustache está fora da rede de auto-escape do Mustache, então uma edição futura que
  adicione um novo `data-*` sem `s()` não tem barreira alguma. Reporte mesmo com o código
  atual seguro (`finding_type: best_practice`, categoria `output_api`, severidade `info`),
  recomendando trocar por chaves nomeadas em duplo-mustache
  (`data-x="{{data_x}}"`) no template, uma por atributo. Não reporte como achado de
  segurança se o valor concatenado é markup estático de verdade (sem interpolação) — isso é
  o caso normal do `L2-XSS-1`, não este. *(Caso de referência: `filter_playerhud`,
  2026-09-03 — `render_drop()`/`drop.mustache`, `$dataattributes`; uma auditoria anterior
  tinha lido o mesmo trecho e classificado como ponto forte, sem esta regra para sinalizar a
  fragilidade.)*
- **L2-SAN-1** — Variáveis irmãs atribuídas no mesmo bloco condicional devem ter tratamento
  de saída **consistente**. Se `$a = format_string($x)` e `$b = $y` cru convivem no mesmo
  `if`/`else` e ambas vão para template, `$b` é suspeita — reporte.
- **L2-FN-1** — `unserialize_object()` no lugar de `unserialize()`.
- **L2-FN-2** — Todo segredo guardado pelo plugin (chave de API, token de acesso, senha, client
  secret) fica criptografado. Nunca `admin_setting_configtext`. Segredo **novo** do site usa setting
  criptografada (subclasse de `admin_setting_encryptedpassword` que também mascara o `config_log`;
  referência: `local_aihub`, `classes/admin/setting_secret.php`). Segredo por usuário, em
  `user_preferences` ou em tabela do plugin, é cifrado com `\core\encryption`. Também reportar:
  cifrar/decifrar sem conferir se o arquivo da chave do site já existe, num caminho que roda pela
  linha de comando (como `root`, cria a chave com dono errado e o site deixa de ler); valor que não
  decifra sendo enviado adiante; exportação de privacidade que devolve o segredo em vez de dizer
  que ele existe. `admin_setting_configpasswordunmask` em código já publicado é **sugestão**
  (`finding_type: suggestion`), não violação: deixa o valor em texto puro no banco, em dumps e em
  presets de administração, mas reprovar plugin publicado por isso retroativamente geraria ruído.
- **L2-FN-3** — Proibidos: `eval()`, `preg_replace()` com `/e`, crase para shell, `goto`.
- **L2-DEL-1** — Toda tabela chaveada por ID de instância do próprio plugin é apagada no hook
  correspondente (`instance_delete()` para blocos, `<mod>_delete_instance()` para atividades).
  Hook que apaga só a linha-pai e esquece tabela-filha é o mesmo bug de forma sutil.
- **L2-DEL-2** — Toda tabela chaveada por `courseid` precisa de observer de
  `\core\event\course_deleted`. O `KEY TYPE="foreign"` do `install.xml` é documentação, não
  constraint. Exceção: tabela puramente de log/auditoria.
- **L2-DEL-3** — Tabela chaveada por `cmid` (comum em `local_*` e `block_*` que acompanham
  atividades alheias): o observer de `\core\event\course_module_deleted` cobre só a exclusão de
  **uma** atividade. Ao apagar um curso, `remove_course_contents()` apaga `course_modules` direto,
  **sem** disparar `course_module_deleted` (ver "Padrões do core"). Um comentário do plugin que
  diz o contrário ("o core já dispara o evento por módulo") é afirmação a conferir, não
  mitigação. `remove_course_contents()` também roda na restauração com "Excluir o conteúdo do
  curso atual" (`restore_dbops::delete_course_content()`), que não despacha hook nenhum. Forma
  certa: gravar `courseid` na tabela e observar `\core\event\course_content_deleted`, o único
  sinal comum aos dois caminhos (dispara no fim, quando os módulos já sumiram, por isso o
  `courseid` gravado), apagando pelo índice. O hook `\core_course\hook\before_course_deleted`
  (desde o 4.5.0) cobre só a exclusão do curso, não a restauração: ainda é achado (`low`), e o
  docblock que admite a lacuna não o refuta. Sem limpeza nenhuma: `compliance`/`privacy_api`
  ou `code_quality`/`robustness`, `low` (linhas órfãs com dado pessoal, fora do alcance da
  Privacy API, cujo `get_contexts_for_userid()` faz JOIN com o contexto do módulo apagado). Limpeza por purge do
  site inteiro (`cmid NOT IN (SELECT id FROM {course_modules})`) dentro do observer de
  `course_deleted`: funciona, mas varre a tabela toda a cada curso apagado (e uma vez por curso
  numa exclusão de categoria) → `best_practice`/`performance`, `low`. O mesmo purge num passo de
  upgrade, uma vez só, é aceitável. *(Caso de referência: `local_resourcestats` 2026-12-03,
  achado do MDL Shield; a ferramenta tinha listado o purge como ponto forte, repetindo o docblock
  errado do observer. Na rodada seguinte, a lacuna da restauração com o hook.)*
- **L2-BAK-1** — Toda coluna do `install.xml` espelhada no `backup_nested_element(...)`
  correspondente; toda FK remapeada no restore via `get_mappingid()`.
  - **Eventos (`get_objectid_mapping()`/`get_other_mapping()`): conferir antes se o log do evento
    entra no backup.** O backup de curso só leva os logs do contexto do curso
    (`backup_course_task`) e de cada atividade (`backup_activity_task`); o `logstore_standard`
    escolhe as linhas por `contextid` exato. O `backup_block_task` não tem passo de logs, e eventos
    de contexto de sistema ou de usuário também ficam de fora. Só reportar mapeamento ausente quando
    o evento é disparado no contexto do curso ou de um módulo (`context_module`); num evento de
    bloco, sistema ou usuário o restore de logs nunca o vê, e o achado é falso positivo. Num `mod_*`
    é achado real: sem mapeamento, o log restaurado guarda os IDs do curso de origem.
    *(Caso de referência: `block_playerhud` 2026-12-19, cinco eventos de contexto de bloco
    reportados; um teste com backup e restore de logs nos três branches mostrou que nenhum log de
    bloco chega ao curso restaurado, enquanto o `course_viewed` de controle chega.)*
- **L2-PRIV-1** — Coluna nova em tabela já declarada em `add_database_table()` precisa de
  decisão explícita: entrar no array de campos ou ganhar comentário dizendo por que não
  carrega dado pessoal. `finding_type: compliance`, categoria `privacy_api`.
- **L2-PRIV-2** — `delete_data_for_user` e `export_user_data` cobrem todo dado pessoal
  armazenado; preferências em `export_user_preferences`; destino externo declarado com
  `add_external_location_link()`. `finding_type: compliance`, categoria `privacy_api`,
  severidade `low` — ver também `L4-PRIV-1`, que é o padrão mais comum desse tipo de achado.
- **L2-AI-1** — Saída de IA é entrada não-confiável: validar estrutura e passar por
  `format_text` antes de exibir/persistir. Nunca injetar resposta de IA direto em HTML ou
  banco.
- **L2-PKG-1** — Script de seed/demo (`cli/seed*.php`) fica no repo mas **não** no ZIP do
  Plugin Directory: precisa de `export-ignore` num `.gitattributes` na raiz, além das guardas
  de CLI/`--password`/site-de-dev. *(Pega o achado PH-3.)* Script de dev empacotado mas
  bem guardado é `finding_type: best_practice`, categoria `packaging`, `low`; sem as guardas
  (roda em produção, cria contas com senha fixa), é `security`.
- **L2-EXC-1** — `coding_exception` é para erro de programador. Regra de negócio que usuário
  normal alcança usa `moodle_exception` com string traduzida. `finding_type: code_quality`,
  categoria `error_handling`: `low` quando um usuário comum chega na exceção por uso normal
  (dois cliques simultâneos, aba velha), `info` quando só se chega editando a URL à mão.
- **L2-SQL-2** — `ORDER BY` com coluna variável validado contra allow-list.
- **L2-CDN-1** — Biblioteca de terceiro empacotada no plugin e declarada em
  `thirdpartylibs.xml`; nunca carregada de CDN em runtime. (Endpoint de *serviço* — YouTube,
  API de LLM — é outra coisa e é permitido, mas exige declaração no Privacy Provider.)
- **L2-AVAIL-1** — Toda condição `availability_*` deve honrar `$not` num único ponto de
  saída: `\core_availability\condition::check_available()` devolve `is_available($not, ...)`
  literalmente, sem inverter — quem inverte é a própria condição. Padrão certo:
  `$allow = <checagem>; if ($not) { $allow = !$allow; } return $allow;`. `return` de dentro
  de cada branch é o bug clássico: `$not` vira letra morta em toda subclasse, e uma
  restrição "aluno NÃO pode" libera exatamente quem deveria bloquear. `get_description()`
  precisa do texto negado correspondente (`requires_item` vs `requires_not_item`), nunca a
  frase afirmativa disfarçada. Cobertura de teste com `$not=true` é obrigatória para cada
  subtipo — sem ela, nem line coverage nem mutation testing pegam a ausência do `if`.
- **L2-AVAIL-2** — `get_description()` de uma condição `availability_*` não deve chamar
  `format_string()`/`format_text()` diretamente sobre nome/texto vindo do banco. O core
  documenta que o ambiente (`$PAGE`/modinfo) pode não estar pronto no momento em que
  `get_description()` roda, e por isso `\core_availability\condition` expõe os marcadores
  adiados `description_format_string()`/`description_callback()`, resolvidos depois por
  `info::format_info()`. Referência: `availability_profile` usa
  `description_format_string()`, `availability_grade` usa `description_callback()`. Chamar
  `format_string()` na hora não é XSS (a limpeza acontece igual), é quebra de contrato —
  fica frágil a mudanças em quando/como a descrição é coletada (render em lote, restore).
  `finding_type: code_quality`, categoria `core_api_misuse`, severidade `low`.
- **L2-COUPLE-1** — Plugin com dependência forte declarada (`$plugin->dependencies` no
  `version.php`) que lê tabelas do plugin companheiro direto por SQL, em vez de por uma API
  publicada dele, não é falha de segurança — é achado arquitetural
  (`finding_type: best_practice`, categoria `coupling`, severidade **`low`**), desde que toda
  consulta já esteja parametrizada e escopada por instância. Casos de referência, ambos
  `low`: `filter_playerhud` (2026-09-03), `availability_xpstore` (2026-10-02). Reporte
  quando: (a) existe função pública equivalente que o
  código *não* usa para alguns campos mas usa para outros (inconsistência vale a pena
  registrar), ou (b) nenhuma API existe e o plugin lê 3+ tabelas internas do companheiro. Não
  reporte como achado de segurança — é nota de manutenibilidade sobre fragilidade a mudança
  de schema no plugin companheiro, com o `is_available()`/fallback correspondente checado
  para confirmar que falha de forma segura (fail-closed) se a tabela/coluna mudar.

---

## Camada 3 — Superfície específica deste ecossistema

Não nomeadas pelas camadas acima, mas reais nestes plugins (o relatório público do
`block_playerhud` elogiou justamente as defesas correspondentes — logo, é superfície viva).

- **L3-SSRF-1** — Chamada HTTP externa com URL influenciável por config ou usuário: o destino
  **validado** tem que ser o destino **contatado**. Checar a URL antes da requisição não
  basta — resolver o DNS antes **não** impede rebinding, porque o cURL resolve de novo ao
  conectar. Exigir as quatro coisas:
  1. **Validação do endereço:** HTTPS; recusar loopback, privado, link-local e reservado
     (`FILTER_FLAG_NO_PRIV_RANGE | FILTER_FLAG_NO_RES_RANGE`) **e** o que esses flags deixam
     passar — IPv4 embutido em IPv6 (`::ffff:127.0.0.1`, `::7f00:1`, NAT64 `64:ff9b::/96`),
     `100.64.0.0/10` (onde nuvens como a Alibaba servem metadata), `192.0.0.0/24`,
     `198.18.0.0/15`; IPv6 entre colchetes (`parse_url()` devolve `[::1]`, que não casa com
     `::1` nem passa em `FILTER_VALIDATE_IP`).
  2. **Falha fechada:** host que não é IP e cuja resolução volta **vazia** é recusado. Um laço
     `foreach` sobre a lista vazia que termina em `return true` aprova `127.1`, `2130706433`,
     `0x7f000001` e `0177.0.0.1`, que o resolvedor do cURL aceita como loopback.
  3. **Sem redirect:** `CURLOPT_FOLLOWLOCATION => 0` (o `\curl` do core segue até 10 por
     padrão e, com `setHeader()`, leva a credencial junto ao novo host), ou validação de cada
     salto.
  4. **IP fixado:** passar `CURLOPT_RESOLVE` com os endereços validados. Opção por chamada
     sobrescreve a fixação do próprio core.
  Na **severidade**, considere a ficha "Padrões do core" abaixo: num site padrão o helper de
  segurança do core está **ligado** e barra redirect para RFC-1918/loopback/`169.254.169.254`;
  o que sobra costuma ser faixa fora da blocklist padrão, ou site cujo admin esvaziou a lista
  → em geral `low`/`medium`, e `high` só com caminho provado que contorna também o core.
  Validação só da URL **não** é "ponto forte" de SSRF. Categoria: `unauthorised_access`.
  *(Caso de referência: `local_aihub` 2026-10-09 — validação prévia com DNS, mas redirect
  seguido, sem IP fixado e falha aberta em DNS vazio; o relatório da ferramenta a listou como
  ponto forte.)*
- **L3-EXPORT-1** — Download com `\core\dataformat::download_data()` (ou `\core\dataformat`
  em geral). O formato vem de um parâmetro, e `PARAM_ALPHA`/`PARAM_ALPHANUMEXT` só validam o
  **tipo**: qualquer writer habilitado no site é aceito, não só os que a interface oferece. Os
  writers `html` e `pdf` declaram `supports_html()` e escrevem a célula **crua**
  (`html_writer::tag('td', $cell)` e `TCPDF::writeHTMLCell()`); o core só troca imagens de
  `pluginfile.php`. Então confira o que entra nas células:
  - célula vinda de `format_string()` (HTML já escapado), `s()`, número ou data: seguro;
  - célula com texto **decodificado** — `html_entity_decode()`, `strip_tags()` seguido de decode,
    helper do tipo `plain_string()`/`text::plain()` (certo para CSV, Excel e `{{ }}` do Mustache)
    — vira markup vivo: um nome gravado como `&lt;img src=...&gt;` (o `PARAM_TEXT` do formulário
    preserva as entidades) sai como `<img src=...>`. No `pdf`, o TCPDF busca o `src` **pelo
    servidor** com `curl_init()` cru, fora do `curl_security_helper` (SSRF cego que ignora
    `curlsecurityblockedhosts`/`curlsecurityallowedport`, repetido por linha do export). No
    `html`, o arquivo baixado leva script.
  Correção: allow-list dos formatos que a interface oferece (`in_array($format, ['csv',
  'excel'], true)`) ou o callback de `download_data()` escapando quando `$supportshtml` for
  verdadeiro (`fn($row, $supportshtml) => $supportshtml ? array_map('s', $row) : $row`).
  Severidade: o SSRF atinge o servidor e a rede interna, ou seja, fora do curso de quem planta;
  com professor plantando e disparando → `security`/`unauthorised_access`, **`medium`**. Só o
  `html` (sem `pdf` habilitado) → `low`. Formato sem allow-list mas com toda célula escapada →
  `code_quality`/`input_validation`, `info`. "O core faz igual" não refuta: `report_progress` e
  `user_bulk_download.php` também não têm allow-list, mas mandam ao writer texto escapado ou que
  não passou por decode. *(Caso de referência: `local_resourcestats` 2026-12-03, achado do MDL
  Shield. A rodada de 2026-09-10 tinha achado o parâmetro sem allow-list e a verificação o
  descartou, porque testou só um formato inválido — que gera erro — e não um válido que a
  interface não oferece.)*
- **L3-TLS-1** — Requisição feita com `\curl` do core que leva credencial (`Authorization`,
  `Bearer`, `x-api-key`/`x-goog-api-key`, token na URL ou no corpo) precisa ligar
  `CURLOPT_SSL_VERIFYPEER => 1`. O `\curl::resetopt()` deixa a verificação da cadeia
  **desligada** (`VERIFYPEER = 0`); só o nome do host é conferido (`VERIFYHOST = 2`), então um
  certificado autoassinado com o nome certo é aceito por quem está no caminho da rede.
  `\core\http_client` (Guzzle) verifica por padrão e não tem esse problema. Categoria:
  `confidential_info_leakage`; `medium` com credencial que vale dinheiro ou acesso, `low` sem
  credencial. *(Caso de referência: `local_aihub` 2026-10-09.)*
- **L3-RACE-1** — Operação que concede recompensa, executa troca ou consome item limitado
  precisa de lock (`\core\lock\lock_config`) **e** revalidação de limite/cooldown dentro do
  lock. Sem isso, duplo-clique vira duplicação de item. Categoria: `data_loss`.
- **L3-RAND-1** — Token/segredo gerado com `rand()`/`mt_rand()`/`uniqid()` é previsível — usar
  `random_int()` ou `random_string()`. Categoria: `confidential_info_leakage`.
- **L3-PATH-1** — Parâmetro que vira caminho de arquivo validado contra travessia (`../`);
  preferir a File API a manipulação direta de caminho. Categoria: `unauthorised_access`.
- **L3-LIB-1** — Biblioteca embarcada em versão desatualizada é superfície de CVE. Categoria:
  `buffer_overruns`.
- **L3-LEGACY-1** — Classe/função do core usada pelo seu **alias legado** em vez do nome
  canônico (ex.: `\moodle_text_filter`, mantido só por `class_alias()` para
  `\core_filters\text_filter`; `print_error()`). Sem impacto de segurança hoje, mas quebra
  quando o core remove o alias. Reporte como `finding_type: code_quality`, categoria
  `deprecated_api`, severidade `info` (`low` se o alias já emite aviso de depreciação no
  `requires` mínimo do plugin), citando o nome canônico. Confirme que é alias de verdade
  (procure o `class_alias()` no core) antes de reportar.

  **Antes de recomendar QUALQUER troca de API, confirme que o substituto existe na versão
  mínima que o plugin declara em `$plugin->requires`.** Recomendar uma API mais nova que o
  piso do range quebra o plugin justamente onde ele precisa funcionar. Verifique lendo o
  core da versão mínima, não de memória. Se o substituto não existir lá, ou não recomende a
  troca, ou deixe explícito que ela exige subir o `requires`.

  Caso concreto verificado: `\core_filters\text_filter` existe desde a **4.5**
  (`filter/classes/text_filter.php`, arquivo idêntico em 4.5.10 e 5.2.1), então a troca é
  segura para um plugin com piso 4.5. O alias `\moodle_text_filter` serve apenas a plugins
  escritos para **4.4 ou anterior** — para um plugin 4.5+ ele não agrega compatibilidade
  nenhuma, só dívida.

- **L3-DOS-N1** — Antipadrão N+1 (`$DB->get_record`/`get_records`/`get_field` dentro de
  `foreach`/`for`/`while`, ou um callback chamado uma vez por item que faz a própria
  consulta) **não é achado de segurança na maioria dos casos**. Classifique assim:
  - `finding_type: security`, categoria `dos` — só quando o número de iterações é
    controlado por entrada não confiável e sem limite superior (lista enviada pelo usuário,
    resultado de busca sem paginação): um atacante consegue escalar o custo por conta
    própria.
  - `finding_type: best_practice`, categoria `performance`, severidade `low` — quando o laço
    roda num caminho comum de renderização (página do curso, view da atividade, relatório,
    tabela) e as iterações crescem com os dados (linhas, usuários, instâncias). Caso de
    referência: `tool_activitydates` (consulta por linha ao montar a tabela de datas).
  - `finding_type: best_practice`, `info` — laço de tamanho fixo e pequeno, script de CLI
    ou de desenvolvimento, caminho executado raramente (instalação, upgrade, tarefa
    agendada com volume pequeno).

  Não confie em PHPStan pra isso — nível 6-9 não detecta N+1 (não é erro de tipo), então essa
  regra só é aplicável na Fase C (varredura semântica), nunca na triagem do PHPStan.

---

### Padrões do core que mudam a severidade (verificados no código do core)

Antes de afirmar que uma proteção do core está **desligada** ou **ligada**, confira aqui ou no
código (`lib/filelib.php`, `lib/classes/files/curl_security_helper.php`,
`admin/settings/security.php`). Verificado em 2026-10-09 contra 4.5, 5.1 e 5.3.

- **`\curl` (`lib/filelib.php`, `resetopt()`):** `CURLOPT_SSL_VERIFYPEER = 0`,
  `CURLOPT_SSL_VERIFYHOST = 2`, `CURLOPT_FOLLOWLOCATION = 1`, `CURLOPT_MAXREDIRS = 10`. O
  redirect é emulado em PHP: cada salto passa pelo helper de segurança. Ao mudar de host, o
  core só remove o cabeçalho `Authorization:` que veio na **opção** `CURLOPT_HTTPHEADER`;
  cabeçalhos definidos com `setHeader()` e qualquer outro cabeçalho de chave
  (`x-goog-api-key`, `x-api-key`) **seguem** para o host do redirect, junto com o corpo do
  POST. Ou seja, redirect seguido com `setHeader()` entrega a credencial ao outro host
  (`lib/filelib.php`, laço de redirect, `$isdifferenthost`). Opções passadas na chamada
  (`$curl->post($url, $body, $options)`) sobrescrevem as do objeto, inclusive o
  `CURLOPT_RESOLVE` que o core define.
- **`curl_security_helper`:** **ligado por padrão.** A instalação grava
  `curlsecurityblockedhosts` = `127.0.0.0/8`, `192.168.0.0/16`, `10.0.0.0/8`,
  `172.16.0.0/12`, `0.0.0.0`, `localhost`, `169.254.169.254`, `0000::1` e
  `curlsecurityallowedport` = `443`, `80`. Host que não resolve é **bloqueado**; os IPv4
  resolvidos são fixados com `CURLOPT_RESOLVE`. Fica de fora da lista padrão: `100.64.0.0/10`,
  IPv6 ULA (`fc00::/7`) e link-local (`fe80::/10`) e o resto de `169.254.0.0/16`. Só fica
  desligado se o admin esvaziar as duas listas.
- **`\core\http_client` (Guzzle):** verifica TLS por padrão e aplica o mesmo helper a cada
  redirect.
- **`PARAM_URL`:** rejeita IPv6 literal entre colchetes e as formas decimal, hexadecimal,
  octal e abreviada de IPv4 (`2130706433`, `0x7f000001`, `0177.0.0.1`, `127.1`). Um validador
  que só é alcançável depois de `PARAM_URL` herda essa proteção, mas uma função de segurança
  deve estar certa por si só — o defeito existe (`low`), a exploração depende de outro caminho.
- **PHP `filter_var(..., FILTER_FLAG_NO_PRIV_RANGE | FILTER_FLAG_NO_RES_RANGE)` (PHP 8.2):**
  **aprova** `::ffff:127.0.0.1`, `::7f00:1`, `64:ff9b::7f00:1`, `100.64.0.1`,
  `100.100.100.200`, `192.0.0.1` e `198.18.0.1`.
- **Rate limit do `core_ai`:** por provider, por usuário e global por hora, **desligado** por
  padrão, checado em `process_base` — vale para qualquer consumidor do Manager, não para
  chamadas que não passam pelo `core_ai`.

Verificado em 2026-12-03 contra 4.5, 5.1 e 5.3:

- **`\core\dataformat`:** `download_data()` aceita qualquer writer habilitado (instalação padrão:
  `csv`, `excel`, `html`, `json`, `ods`, `pdf`), aceita qualquer `iterable` como linhas (um
  generator evita montar tudo na memória) e chama `core_php_time_limit::raise()`, que tira o
  limite de tempo. `html` e `pdf` têm `supports_html() = true` e escrevem a célula sem escapar;
  `format_record()` só troca imagens de `pluginfile.php`. O callback opcional recebe
  `($row, $supportshtml)` justamente para o plugin escapar.
- **TCPDF (`lib/tcpdf`):** `<img src="http...">` dentro de `writeHTMLCell()` passa por
  `TCPDF_STATIC::url_exists()`, que usa `curl_init()` cru: segue redirect, timeout de 5 s para
  conectar e 30 s no total, user-agent `tcpdf`. O `lib/pdflib.php` não define `K_CURLOPTS`,
  então nenhuma proteção do Moodle (`curl_security_helper`, proxy) se aplica. O writer `pdf`
  renderiza cada célula duas vezes (uma num clone para medir a altura).
- **Exclusão de curso:** `delete_course()` despacha `\core_course\hook\before_course_deleted`
  (existe desde o 4.5.0), depois chama `remove_course_contents()`, que apaga as linhas de
  `course_modules` com `delete_records()` direto — **não** chama `course_delete_module()` nem
  dispara `\core\event\course_module_deleted` —, dispara `course_content_deleted` no fim dela e
  por último dispara `course_deleted`. A restauração com "Excluir o conteúdo do curso atual"
  chama `remove_course_contents()` sem hook: só `course_content_deleted` dispara.
- **Capabilities de relatório só de leitura do core** (`report/log:view`,
  `report/outline:view`, `report/participation:view`, `report/progress:view`,
  `report/completion:view`): arquétipos `teacher`, `editingteacher` e `manager`. O professor sem
  edição vê relatórios de atividade por padrão.

### Validadores de URL são executados, não só lidos

A checagem determinística executa, dentro do container, todo método do plugin que recebe uma
URL e mora num arquivo com validação de IP, contra uma lista de entradas de bypass, e reporta
as que forem aceitas. Na verificação, trate a lista como fato (o método aceitou aquela
entrada) e julgue só a exploração: se a entrada chega ao método por algum caminho real e se o
core barra depois. A existência de um teste (`test_..._blocks_dns_rebinding`) não prova que o
validador está certo.

## Camada 4 — Qualidade, conformidade e boas práticas

Achados com `finding_type` diferente de `security`. Derivadas dos padrões que se repetem na
amostra de calibração (67 revisões de plugins publicadas até 02/10/2026) e de achados reais
deste ecossistema. Contam para a nota exatamente como os de segurança — e são a maior parte
do que separa um A de um A+.

### Vocabulário de `category` para os tipos não-segurança

| `category` | `finding_type` usual | Quando |
|---|---|---|
| `core_api_misuse` | `code_quality` | Contorna uma API do core que existe para aquilo (escrita direta em tabela do core, `curl` cru, DDL fora do upgrade, download com `header()`/`readfile()`) |
| `robustness` | `code_quality` | Falha com entrada válida mas incomum, retorno não verificado, resposta externa sem validação, config lida que não existe |
| `business_logic` | `code_quality` | Estado inválido que o plugin deixa criar e depois não consegue tratar |
| `input_validation` | `code_quality` | Formulário/setting sem validação de limites ou com `PARAM_*` errado para o dado |
| `output_api` | `code_quality` / `best_practice` | Saída sem `format_string()`/`s()` sem caminho de exploração; HTML montado à mão |
| `error_handling` | `code_quality` | Exceção errada para o caso, erro engolido em silêncio |
| `deprecated_api` | `code_quality` | Alias legado, sintaxe depreciada na versão de PHP suportada |
| `i18n` | `code_quality` | Texto visível ao usuário fixo no código em vez de `get_string()` |
| `debug_leftover` | `code_quality` | `error_log()`, `var_dump()`, `print_r()`, `console.log()` em caminho de produção |
| `privacy_api` | `compliance` | Privacy Provider declara menos do que o plugin guarda, ou não exporta/apaga o que declara |
| `packaging` | `best_practice` / `code_quality` | Arquivo que não deveria ir no ZIP; README contradizendo `version.php` |
| `capability_definition` | `best_practice` | Risco ou `captype` errado em `db/access.php` |
| `performance` | `best_practice` | N+1 em caminho comum, consulta por página que poderia ir para cache |
| `coupling` | `best_practice` | Leitura direta das tabelas internas de outro plugin |
| `testing_ci` | `best_practice` | CI com checagens desligadas; ausência de testes (`info`) |
| `dead_code` | `best_practice` | Classe, função ou variável sem uso (`info`) |

### Regras

**Uso da API do core**

- **L4-API-1** — Escrita direta (`insert_record`/`update_record`/`delete_records`/`set_field`)
  em tabela de **outro componente** — `user`, `user_info_data`, `course`, `course_modules`,
  tabelas de instância de outros módulos, `grade_*`, `groups*`, `role_assignments`,
  `user_enrolments`, `files` — em vez da API dele (`user_update_user()`,
  `profile_save_data()`, `course_update_module()`/`set_coursemodule_*`, `grade_update()`,
  `groups_*`, `role_assign()`, File API). A API dispara eventos, limpa caches e aplica as
  regras que a escrita direta pula. `code_quality`/`core_api_misuse`, `low`.
  *(Casos de referência: `local_sentinel`, `tool_activitydates`.)*
  - **Não reportar** a escrita direta só no texto (`intro`/`content`) da tabela de instância de outro
    módulo quando o código explica por que a faz e repete o que importa de uma edição: o core não tem API
    para mudar só esse campo (`update_moduleinfo()` exige o formulário inteiro e refaz notas, conclusão e
    calendário; `<mod>_update_instance()` com dados parciais apaga campos de módulos de terceiros), e o
    plugin reconstrói o cache do curso, atualiza os eventos do calendário e dispara
    `course_module_updated`. Sem essas três etapas ou sem o comentário, o achado vale. *(Caso de
    referência: `block_playerhud`, shortcodes de drop, decisão de 15/10/2026, reportado de novo em
    19/12/2026.)*
- **L4-API-2** — Leitura direta de `{logstore_standard_log}` em código de produção. O admin
  pode desativar o log padrão ou usar outro leitor; o relatório fica vazio sem aviso. Usar
  `get_log_manager()->get_readers('\core\log\sql_reader')` e `get_events_select()`.
  `code_quality`/`core_api_misuse`, `low`. *(Casos de referência: mod_playergroup 2026-10-02.)*
- **L4-API-3** — Requisição HTTP com `curl_init()`/`file_get_contents('http…')`/`fsockopen()`
  em vez de `\core\http_client` ou `\curl` do core: pula proxy, lista de hosts bloqueados e
  portas permitidas configurados pelo admin. `code_quality`/`core_api_misuse`, `low`
  (vira `security`/`unauthorised_access` se a URL for influenciável — ver `L3-SSRF-1`).
  *(Casos de referência: `tool_realtime`.)*
- **L4-API-4** — Download montado com `header()` + `readfile()`/`echo` em vez de
  `send_file()`/`send_temp_file()`/`send_stored_file()` ou `\core\dataformat`.
  `best_practice`/`core_api_misuse`, `low`. *(Casos de referência: `quiz_exportattemptscsv`.)*
- **L4-API-5** — DDL (`$dbman->create_table`/`drop_table`/`add_field`/`drop_field`) fora de
  `db/upgrade.php`/`db/install.php`. `code_quality`/`core_api_misuse`, `low`.
  *(Casos de referência: `mod_elang`.)*
- **L4-API-6** — `unserialize()` sem `['allowed_classes' => false]` mesmo sobre dado do
  próprio core (ex.: `lesson.conditions`). `code_quality`/`core_api_misuse`, `low`.
  *(Caso de referência: `tool_aiagent` — o único achado do plugin, e bastou para tirar o A+.)*
- **L4-API-7** — SQL específico de um banco (variáveis de usuário do MySQL, `GROUP_CONCAT`,
  `IF()`, `FROM_UNIXTIME`) onde existe forma portável ou helper do `$DB` (`sql_concat`,
  `sql_group_concat`, funções de janela). `code_quality`/`core_api_misuse`, `low`.
  *(Casos de referência: `quiz_exportattemptscsv`.)*
- **L4-API-8** — Função de uma biblioteca do core (`filelib.php`, `gradelib.php`,
  `completionlib.php`, `grade/constants.php`) usada sem o `require_once` correspondente, em
  código que roda em páginas que não carregam essa biblioteca. Fatal intermitente, depende
  da página. `code_quality`/`robustness`, `low`. *(Casos de referência: `mod_kahoodle`.)*
  **Não é achado:** funções de `course/lib.php` e `course/format/lib.php` (`get_section_name()`,
  `course_get_format()`) chamadas quando o código já tem um `section_info` ou já passou por
  `get_fast_modinfo()`. O construtor de `section_info` faz o `require_once` de `course/lib.php`,
  que carrega `course/format/lib.php`, mesmo com o cache `coursemodinfo` quente e no curso da
  página inicial (`SITEID`), onde `$PAGE->set_course()` não o carrega. Verificado em execução
  no 4.5, 5.1 e 5.3. A dispensa vale só para essas duas bibliotecas.

**Robustez e regra de negócio**

- **L4-ROB-1** — Formulário (`mod_form.php`, `moodleform`, `settings.php`) com campo numérico
  sem `validation()` para limites óbvios (mínimo ≥ 1, mínimo ≤ máximo, data de início antes
  do fim) quando um valor fora da faixa deixa a atividade inutilizável. Mesmo sendo
  configuração do próprio professor, é `code_quality`/`input_validation`, `low`: o core sempre
  valida isso nos próprios formulários.
  *(Casos de referência: mod_playergroup 2026-10-02 — `maxmembers = 0` deixa todo grupo "cheio".)*
- **L4-ROB-2** — Estado que um caminho de escrita deixa criar e que o caminho de leitura ou
  de consumo depois rejeita para sempre. Procure ativamente: para cada guarda do tipo "se X
  está vazio/inválido, recusar" num caminho de uso, confira se os caminhos de criação e de
  edição impedem gravar X vazio/inválido. Validação só no JavaScript não conta.
  `code_quality`/`business_logic`, `low`. *(Casos de referência: mod_playergroup 2026-10-02 — grupo
  protegido gravado sem senha, que `join_group` recusa para sempre.)*
- **L4-ROB-3** — Resposta de serviço externo (API HTTP, IA, LDAP) usada sem validar a
  estrutura (`$data['x']['y']` direto) ou sem tratar falha da chamada. `code_quality`/
  `robustness`, `low`. *(Casos de referência: `aiprovider_openwebui`, duas vezes.)*
- **L4-ROB-4** — Valor sanitizado/validado numa variável e o valor cru usado logo depois no
  lugar dela; ou config lida (`get_config()`) com um nome que `settings.php`/o upgrade nunca
  gravam (nome antigo após migração, erro de digitação). `code_quality`/`robustness`, `low`.
  *(Casos de referência: `tool_courserating`, `tool_vault`, `local_h5pthemer`.)*
- **L4-ROB-5** — Retorno de API do core que sinaliza falha com `false`/`null` ignorado, com o
  fluxo seguindo como se tivesse dado certo: `groups_add_member()`, `$DB->get_record()` sem
  `MUST_EXIST` desreferenciado em seguida, `\core_user::get_user()` sem checar o retorno,
  registro referenciado (curso, módulo, usuário) que pode ter sido apagado e estoura
  `dml_missing_record_exception`. `code_quality`/`robustness`, `low`.
  *(Casos de referência: `local_listcoursefiles`, `availability_language`,
  `availability_coursecompleted`.)*
- **L4-ROB-6** — Conjunto de resultados sem limite carregado inteiro na memória
  (`get_records()`/`get_records_sql()` sobre tabela que cresce com o site, numa tarefa
  agendada, relatório ou web service) quando `get_recordset()` ou paginação resolveriam.
  Inclui o array montado em PHP antes de um download: um export que cruza estudantes ×
  atividades (ou qualquer produto de duas listas que crescem) e só depois chama
  `download_data()`, quando esta aceita um generator. `best_practice`/`performance`, `low`.
  Ao achar um, aplique a regra a **todo** caminho com a mesma forma (export, badges, página de
  relatório, tarefa), não só ao primeiro. *(Casos de referência: `logstore_xapi`,
  `local_profilefield_autofill`, `local_resourcestats` 2026-12-03 — a rodada de 02/12 aplicou a
  regra aos badges e não ao export do curso.)*
  **Estime o tamanho antes de reportar.** O defeito é um conjunto que pode chegar ao
  `memory_limit`, não toda chamada sem paginação. Calcule o pior caso realista (linhas × largura
  da linha) e reporte como `low` só se (a) o conjunto cresce com dados que o plugin não controla
  (logs, usuários do site, arquivos, todos os cursos), ou (b) a linha é larga (`u.*`, texto longo,
  conteúdo de arquivo), ou (c) o pior caso passa de cerca de 25% do `memory_limit` ou de uns 30 mil
  parâmetros num `IN`. Se o conjunto é limitado por entidades que o próprio plugin cria e limita
  (turmas, labs, atividades de um curso) e as linhas são enxutas, reporte no máximo `info`
  (`L4-INFO-1`) com a conta feita. Referência de medida: 50 mil linhas de inscrição com seis campos
  de nome e curso ocupam cerca de 45 MB em PHP, 10 mil ocupam cerca de 10 MB.
  *(Caso de calibração: `local_virtuallab` 2026-12-22 — export de uma turma de até alguns milhares
  de inscrições, medido, sem risco real.)*
- **L4-ROB-7** — Capability concedida em `db/access.php` a um papel que o usuário recebe **ao
  se matricular** num curso (`editingteacher`, `teacher`, `student`) mas verificada só contra
  `context_system::instance()` (ou contexto de usuário). O papel de curso não tem efeito ali:
  quem a recebe só pelo curso nunca passa na checagem, o recurso some ou a página responde
  "sem permissão" para o público a que se destina, e nada acusa erro. Confira, para cada
  `has_capability()`/`require_capability()` com uma capability do próprio plugin: (a) o contexto
  é o do curso ou do módulo onde o recurso é usado? (b) se não há curso (preferências, página
  pessoal), a checagem no sistema vem acompanhada de `get_user_capability_course()`?
  Não é achado: capability só de `manager`/administrador (`moodle/site:config`), a que também
  vai ao arquétipo `user` (todo usuário autenticado), e o caso deliberado e documentado em que o
  recurso pertence ao site inteiro. `code_quality`/`business_logic`, `low`; sobe para `medium`
  quando a capability protege a função central do plugin. *(Casos de referência:
  `local_aihub` v1.3.2 `usepersonalkey` e `mod_codereview` `usepersonaltoken`, ambos corrigidos
  em 08/10/2026 depois de meses sem relato, porque o recurso é opcional e o resto continuava
  funcionando com a chave do site; `local_playergames` `viewdashboard`.)*
- **L4-ROB-8** — Laço ou alocação, no JavaScript, cujo limite vem de dado **armazenado ou
  gerado** e lido no cliente — `data-*` restaurado, JSON de conteúdo salvo, saída de IA, modelo
  importado — usado como contagem de repetição sem teto (`for (i < n)`, `Array.from({length: n})`,
  `.repeat(n)`). O limite que existe só no popup ou no campo (`min`/`max` do HTML, `clamp` do
  `input`) não vale: ele não roda sobre o dado que chega do armazenamento. `parseInt()` e
  `Number.isFinite()` validam o tipo, não o tamanho. Um valor como `100000000` trava a aba de quem
  abrir o conteúdo ou esgota a memória. Cada contagem lida de dado precisa de `Math.min(MAX, ...)`
  com o mesmo teto da interface. `code_quality`/`robustness`, `low`; `security`/`dos`, `low`, quando
  o conteúdo é escrito por um usuário e aberto no navegador de outro. Ao achar um, confira os
  demais laços de renderização do mesmo plugin: o irmão costuma já ter o teto (`tabs` tinha),
  e o que falta é o que sobra. Em PHP, o equivalente (`optional_param()` como contagem) está no
  CLAUDE.md do autor. *(Casos de referência: `tiny_studiolms` 2026-11-15, linhas e colunas do
  bloco de tabela.)*

**Bugs de código**

- **L4-BUG-1** — Erro concreto de programação que faz o código não fazer o que pretende:
  argumentos trocados numa chamada do core (`get_config($nome, $plugin)` no lugar de
  `get_config($plugin, $nome)`, ordem errada em `role_get_name()`), variável ou campo com o nome
  errado (propriedade inexistente, campo de formulário que não existe, nome de módulo errado
  numa consulta), `global $CFG`/`$SESSION` esquecido dentro de uma função, operador errado
  (`|` vs `||`, `&` vs `&&` num `riskbitmask`), espaço faltando ao concatenar SQL, tipo de
  retorno declarado que a função não respeita. `code_quality`/`robustness`. Severidade:
  - `medium` quando o erro desliga por completo uma funcionalidade principal para todo mundo
    numa configuração comum. Casos de referência: "animações nunca aparecem por argumentos
    trocados no `get_config()`" (`local_oc_seasonal_animations`) e "espaço faltando no SQL
    quebra os relatórios" (`tool_mutrain`), ambos `medium`;
  - `low` nos demais casos (falha parcial, caminho raro, efeito só cosmético).
  *(Casos de referência: também `tool_murelation`, `tool_musudo`, `tool_mutenancy`, `tool_mulib`,
  `mod_mubook`, `quizaccess_campla`.)*

**Versão e ciclo de vida do plugin**

- **L4-VER-1** — `$plugin->requires` abaixo da versão do Moodle que de fato tem as APIs que o
  plugin usa, ou `$plugin->supported` contradizendo o que o plugin declara/testa (ex.: faixa
  que pula uma versão no meio). Confira lendo o core da versão mínima: a classe, função ou
  hook existe lá? `code_quality`/`packaging`, `low`. *(Casos de referência: `local_oc_seasonal_animations`,
  `quiz_archive`, `local_information_center`, `qtype_guessit`.)*
- **L4-VER-2** — Plugin que guarda configuração ou dado por curso sem backup/restore, ou que
  escreve em configuração de **outro** componente (ex.: SCSS do tema, config de outro plugin)
  sem desfazer isso em `db/uninstall.php`. `best_practice`/`core_api_misuse`, `low`.
  *(Casos de referência: `block_openbook`, `tiny_fontcolor`, `tool_mulib`.)*

**Higiene que conta como `low`**

- **L4-HYG-1** — Texto visível ao usuário fixo em inglês (PHP, Mustache, JS, título de
  página, `aria-label`, cabeçalho) em vez de `get_string()`/`{{#str}}`/`core/str`.
  `code_quality`/`i18n`, `low`. *(Casos de referência: `format_flexsections`, `local_sentinel`,
  `tool_realtime`, `tiny_studiolms`.)* Comentários, chaves internas e mensagens de `debugging()` não
  contam. Contam também: o rótulo de um provedor devolvido pelo PHP e mostrado na tela (`'Moodle AI'`)
  e o texto de reserva num `catch` (`msg = 'Error. Please try again.'`), que só aparece quando a
  tradução falha e por isso passa despercebido.
- **L4-HYG-2** — Setting ou parâmetro com `PARAM_*` mais frouxo que o dado (URL como
  `PARAM_TEXT` em vez de `PARAM_URL`, número como `PARAM_RAW`). `code_quality`/
  `input_validation`, `low`. *(Casos de referência: `aiprovider_openwebui`.)*
- **L4-HYG-3** — Parâmetro implicitamente nullable (`Tipo $x = null` sem `?Tipo`/`Tipo|null`),
  depreciado no PHP 8.4. `code_quality`/`deprecated_api`, `low`.
  *(Casos de referência: `availability_xpstore`.)*
- **L4-HYG-4** — `error_log()`, `var_dump()`, `print_r()` sem retorno, `console.log()` ou
  `debugger` em caminho de produção. `code_quality`/`debug_leftover`, `low`.
  *(Casos de referência: `local_stackmatheditor`.)*
- **L4-HYG-5** — Saída sem o escape ou a formatação certa quando não há caminho de exploração
  (o valor já foi limpo na escrita, ou só um admin o define): nome de curso, categoria ou
  atividade sem `format_string()`; valor interpolado num `$OUTPUT->confirm()`, num atributo
  HTML ou num template com `{{{ }}}`; cor/rótulo de configuração impresso cru. É
  `code_quality` ou `best_practice`/`output_api`, `low`; com caminho de exploração, é
  `security`/`xss`. *(Casos de referência: `local_h5pthemer`, `mod_mubook` duas vezes,
  `tool_mutenancy`, `tool_userautodelete`, `enrol_coursecompleted` duas vezes,
  `local_information_center`.)*
- **L4-HYG-6** — `defined('MOODLE_INTERNAL') || die();` ausente num arquivo com efeito
  colateral no escopo global. Caso especial: `define()` no topo de um `lib.php`, que esta
  metodologia trata como efeito colateral (casos de referência: `mod_aiescape`, `mod_elang`).
  O moodle-cs (`MoodleInternalSniff`), porém, trata `define()` como declaração sem efeito
  colateral e acusa "Unexpected MOODLE_INTERNAL check" se a guarda for acrescentada. Reporte como
  `code_quality`/`robustness`, `low`, e recomende a correção que satisfaz os dois: trocar os
  `define()` por constantes de classe autoloaded (ex.: `\mod_x\local\constants::FOO`),
  nunca acrescentar a guarda.
- **L4-HYG-7** — Infraestrutura de teste carregada em produção: `require` de `lib/behat/`,
  `behat_util::is_test_site()` ou classe de `tests/` chamada por código que roda em toda
  requisição, só para detectar se o site é de teste. Use `defined('BEHAT_SITE_RUNNING')`.
  `code_quality`/`robustness`, `low`. *(Casos de referência: `tiny_cloze`, `tiny_multilang2`.)*
- **L4-HYG-8** — API de front-end depreciada na faixa de versões que o plugin suporta: classes
  do Bootstrap 4 (`badge-*`, `ml-`/`mr-`, `float-left`, `data-toggle`) num plugin só para
  Moodle 5.x, `window.event`, módulo AMD que não existe (ex.: `core/bootstrap`),
  `new moodle_url()` onde o core passou a exigir `moodle_url::routed_path()`.
  `code_quality`/`deprecated_api`, `low`. Num plugin que suporta 4.5 e 5.x ao mesmo tempo,
  atributo duplicado de propósito (`data-dismiss` + `data-bs-dismiss`) não conta.
  *(Casos de referência: `local_agentdetect`, `tiny_multilang2`, `publisher/exputo/local_profilefield_autofill`,
  `local_oc_seasonal_animations`.)*
- **L4-HYG-9** — Arquivo PHP sem o cabeçalho de licença GPL do Moodle, ou com cabeçalho copiado
  de outro componente (ex.: `install.xml` com `PATH`/`COMMENT` de `mod_folder`).
  `code_quality`/`packaging`, `low`. *(Casos de referência: `local_oc_seasonal_animations`,
  `mod_gcanvas`.)*

**Conformidade (Privacy API)**

- **L4-PRIV-1** — Privacy Provider que declara menos do que o plugin guarda. Os achados de
  compliance da amostra de calibração são quase todos variações disto: `null_provider` (ou metadata
  sem a tabela) enquanto o plugin grava IDs de usuário em tabela própria, preferência do
  usuário em `user_preferences`, payload de eventos num buffer, CSV ou log em disco com dado
  pessoal; ou metadata declarada sem `export_user_data`/`delete_data_for_*` correspondentes.
  Leia `install.xml` inteiro procurando `userid`/campos de pessoa e compare com o provider.
  `compliance`/`privacy_api`, `low`.
  *(Casos de referência: `format_flexsections`, `local_stackmatheditor`, `report_ldapaccounts`,
  `tool_realtime`, `tool_vault` e mais 6 casos na amostra completa.)* Variações também vistas:
  provider que implementa interfaces contraditórias (`null_provider` junto com
  `metadata\provider`, `tool_muloginas`); metadata citando string de idioma inexistente ou
  campo que não existe na tabela (`local_information_center`, `mod_gcanvas`); dado pessoal que
  sobra quando o curso é apagado (`local_quicknote`); prompt do usuário enviado a serviço de
  IA externo sem `add_external_location_link()` (`local_activityfilter`).
- **L4-PRIV-2** — Recurso remoto carregado em tempo de execução, que entrega o IP do usuário a
  um terceiro sem declaração: `@import url(https://fonts.googleapis.com/...)` no CSS,
  `<script src="https://...">` ou `<link href="https://...">` num template; ou biblioteca de
  terceiro empacotada sem `thirdpartylibs.xml`. `compliance`/`privacy_api` (o primeiro) ou
  `compliance`/`packaging` (o segundo), `low`. *(Casos de referência: `qtype_guessit`,
  `local_differentiator`.)*
- **L4-PRIV-3** — Dado pessoal dentro do texto enviado a IA ou a outro serviço externo, quando a
  funcionalidade não precisa dele: prompt de sistema com o nome ou o e-mail do autor do plugin,
  e-mail ou nome do usuário que o plugin acrescenta sozinho ao pedido. Não é achado o texto que o
  próprio usuário digitou ou colou (esse é assunto da declaração do `L4-PRIV-1`). Alinha-se aos
  princípios de proteção de dados e de equidade da IA do Moodle: o prompt não leva PII.
  `compliance`/`privacy_api`, `low`. *(Casos de referência: `tiny_studiolms` 2026-11-15, e-mail
  do autor no prompt de sistema do chat.)*

**Boas práticas que contam como `low`**

- **L4-BP-1** — Configuração resolvida com consultas ao banco em todo carregamento de página
  quando poderia ir para o MUC (`db/caches.php`) ou para o `customdata` do modinfo.
  `best_practice`/`performance`, `low`. *(Casos de referência: `local_h5pthemer`.)*
  **Calibração do tamanho:** é `low` só quando o valor é configuração estática (não muda por ação
  do usuário), ou a consulta varre sem índice, ou roda mais de uma vez por requisição. Uma única
  consulta indexada de existência por usuário (`record_exists` por `userid`) sobre dado que muda
  por ações do próprio plugin, com o motivo de não haver cache já escrito num comentário no
  código, é no máximo `info`: a consulta custa menos que a invalidação de um MUC, e uma
  invalidação esquecida esconde ou mostra o recurso para a pessoa errada. *(Caso de
  referência: `local_virtuallab` `primary_extend`, 2026-12-22.)*
- **L4-BP-2** — Proteção que o plugin delega a uma dependência (sesskey, capability, escape)
  sem conferir no próprio ponto de entrada. `best_practice`/`core_api_misuse`, `low`.
  *(Casos de referência: `mod_kahoodle`.)*
- **L4-BP-3** — Workflow de CI (`.github/workflows/*.yml`) com as checagens do
  `moodle-plugin-ci` comentadas, com `continue-on-error: true` ou desligadas por `if: false`.
  `best_practice`/`testing_ci`, `low`. *(Casos de referência: `report_ldapaccounts`.)*
- **L4-BP-4** — Arquivo de sistema operacional ou de editor no pacote (`.DS_Store`,
  `Thumbs.db`, `*.swp`, `*.orig`), ou README declarando requisito de Moodle/PHP diferente do
  `version.php`. `code_quality`/`packaging`, `low`.
  *(Casos de referência: `availability_xpstore`, `aiprovider_openwebui`.)*
- **L4-BP-5** — Funcionalidade do core reimplementada à mão quando existe helper para aquilo:
  parse de CSV sem `csv_import_reader`, `new file_storage()`/`new stored_file()` em vez de
  `get_file_storage()`, `INSERT` em `role_capabilities` em vez de `assign_capability()`,
  escrita direta nas tabelas de `customfield_*` em vez da API de campos personalizados.
  `best_practice` ou `code_quality`/`core_api_misuse`, `low`.
  *(Casos de referência: `publisher/exputo/local_profilefield_autofill`, `local_listcoursefiles`,
  `tiny_cloze`, `publisher/uaiblaine/local_unlistedcourses`.)*
- **L4-BP-6** — Listener global (`window`, `document`, `body`) registrado dentro de uma função
  chamada mais de uma vez — por nó de `filterContentUpdated`, por abertura de popup ou modal,
  por renderização — sem remoção nem guarda de idempotência. Os listeners se acumulam e cada um
  mantém vivo o nó que capturou, e a cada evento todos rodam. Correção: um único listener no
  `init()` que reconfere o `document`, ou `{once: true}`, `AbortController`, ou uma marca
  (`data-*`) que impede registrar de novo. `best_practice`/`performance`, `low`; `info` quando a
  função roda uma vez por página. *(Casos de referência: `tiny_studiolms` 2026-11-15, `resize`
  em `frontend.js`.)*
- **L4-BP-7** — Dado pessoal de estudante (acessos, datas, notas, nomes de quem fez o quê)
  mostrado ou exportado atrás de uma capability **de edição emprestada do core**
  (`moodle/course:manageactivities`, `moodle/course:update`) em vez de uma capability própria
  de leitura em `db/access.php` com `RISK_PERSONAL`. Não é acesso indevido — a checagem existe e
  está no contexto certo —, é perda de controle do admin: não dá para dar o relatório ao
  professor sem edição, nem tirá-lo do professor editor, sem mexer em quem edita o curso. Se a
  mesma capability decide também outra coisa (quem fica fora da contagem, quem vê o botão de
  edição), as duas decisões ficam amarradas. Correção: `<tipo>/<nome>:view`, `captype` `read`,
  arquétipos iguais aos relatórios de leitura do core (`teacher`, `editingteacher`, `manager`,
  ver "Padrões do core") e, para não mudar quem já via em sites existentes,
  `clonepermissionsfrom` da capability usada antes. `best_practice`/`capability_definition`,
  `low`. Não reporte quando o plugin só mostra dado agregado sem identificar estudante.
  *(Caso de referência: `local_resourcestats` 2026-12-03, achado do MDL Shield.)*
- **L4-BP-8** — Tabela que cresce por usuário × item (uma linha por estudante por atividade,
  tentativa, acesso) consultada pelo `userid` sozinho — em geral pelo Privacy Provider
  (`get_contexts_for_userid()`, `export_user_data()`, `delete_data_for_user()`), que roda nos
  pedidos de privacidade e nas exclusões automáticas do `tool_dataprivacy` — sem índice que
  **comece** por `userid`. Uma chave única `(cmid, userid)` não serve: só ajuda consulta que
  começa por `cmid`. Correção: `KEY TYPE="foreign"` de `userid` para `user` (a chave estrangeira
  cria o índice), com passo de upgrade `$dbman->add_key()`. Não recomende chave estrangeira numa
  coluna que já é a primeira de outra chave (ex.: `cmid` com `UNIQUE (cmid, userid)`): vira
  índice redundante. Aponte também coluna `NOTNULL="false"` cujo comentário descreve um uso que
  o código não faz mais (ex.: "NULL quando o usuário pede exclusão", com o provider apagando a
  linha). `best_practice`/`performance`, `low`. *(Caso de referência: `local_resourcestats`
  2026-12-03, achado do MDL Shield.)*

**Testes (só quando a auditoria roda com `--with-tests`)**

- **L4-TEST-1** — Teste que não consegue falhar, ou que testa um código que não existe mais:
  `if (...)` no lugar de `it(...)` num teste JS (as asserções nunca rodam), teste ou provider
  de privacidade gravando numa coluna removida do `install.xml`, asserção sobre o retorno de
  sucesso em vez do efeito (o dado gravado). `code_quality`/`robustness`, `low`.
  *(Casos de referência: `tiny_cloze`, `local_information_center`.)* Sem `--with-tests` a pasta
  `tests/` não é lida e esta regra não se aplica.

- **L4-TEST-2** — Teste que concede a capability de um recurso **apenas por um papel atribuído no
  contexto de sistema** (`role_assign($roleid, $userid, context_system::instance())`, em geral
  com o papel `manager`), quando db/access.php a concede a papéis de curso (`editingteacher`,
  `teacher`, `student`). É o único jeito em que uma checagem só no sistema (`L4-ROB-7`) funciona,
  então a suíte passa e esconde o defeito. O teste deve matricular o usuário no curso com o papel
  do arquétipo (`create_and_enrol($course, 'editingteacher')`) e incluir o caso do estudante, que
  continua sem acesso. `code_quality`/`robustness`, `low`. *(Casos de referência: `local_aihub`
  `lib_test::create_permitted_user`, que usava `manager` no sistema.)*

**Quais regras valem dentro de `tests/`.** Teste não roda em produção e existe justamente
para montar cenários que o código de produção não deveria montar. Antes de reportar algo num
arquivo de `tests/` (testes PHPUnit, geradores em `tests/generator/`, contextos e features do
Behat, fixtures), confira esta lista:

- **Valem:** `L4-TEST-1`, `L4-TEST-2`; cabeçalho GPL e `@package` (`L4-HYG-9` — o Plugin Directory exige em
  todo arquivo); sintaxe depreciada da versão de PHP suportada (`L4-HYG-3`); e um
  `L4-BUG-1` que faça o teste não testar o que diz testar (aí reporte como `L4-TEST-1`).
  Também vale qualquer coisa num arquivo de `tests/` que **o código de produção carrega**
  (ver `L4-HYG-7`): o defeito, nesse caso, está no código que carrega.
- **Não valem:** todas as regras de segurança das Camadas 1-3 (o teste não é superfície de
  ataque: não tem `require_login`, não limpa saída, injeta `$_POST` de propósito); escrita
  direta em tabela do core ou de outro plugin para montar o cenário (`L4-API-1`, `L4-BP-5`);
  texto fixo em inglês (`L4-HYG-1`); saída de depuração (`L4-HYG-4`); performance e N+1
  (`L3-DOS-N1`, `L4-ROB-6`, `L4-BP-1`); validação de formulário e `PARAM_*` (`L4-ROB-1`,
  `L4-HYG-2`); Privacy API (`L4-PRIV-*`) — o que importa é o provider, não o teste dele.
- **Na dúvida:** se o "defeito" só existe porque o arquivo é um teste, não reporte.

**Só `info` (não tiram o A+)**

- **L4-INFO-1** — Código morto (classe, função, variável sem uso), reflection para mexer em
  propriedade protegida do core, plugin sem testes automatizados, nomes fixos em inglês em
  componente de data/hora de terceiros, string de idioma sem uso, nome de função enganoso,
  `captype` trocado sem risco faltando. `best_practice`/`dead_code` ou `testing_ci`, `info`.
  *(Na amostra de calibração, dois dos 5 A+ tinham exatamente um `info`; os outros três,
  nenhum achado.)* Exceção: código morto que **quebraria** se fosse alcançado (referência a método ou
  coluna inexistente, falha de autorização latente) é `low` — `local_differentiator`.

---

## Como ler o código

Valem para a varredura, para a verificação e para os pontos fortes. Cada uma vem de um achado
real que esta ferramenta deixou passar (`local_resourcestats`, 2026-12-03, comparado com o MDL
Shield).

- **Comentário e docblock são afirmações, não evidência.** O comentário diz o que o autor
  *acreditava*. Quando ele afirma como o core se comporta ("apagar o curso já dispara o evento
  por módulo", "o core escapa isso", "essa API confere a capability"), confira no código do
  core antes de usar a afirmação como mitigação ou como ponto forte. Afirmação que não bate com
  o core é sinal de defeito logo ali.
- **Aviso em docblock é pista para seguir.** Um helper que avisa "o resultado NÃO é seguro para
  HTML", "não passe para X", "só para CSV" diz exatamente onde procurar: liste todo caminho que
  leva o retorno dele até um destino e confira se algum é o proibido. Nunca cite esse helper
  como defesa de saída sem ter feito isso.
- **Siga o dado até o destino final, inclusive dentro do core.** O defeito pode estar no que o
  core faz com o valor depois que ele sai do plugin: writer de export (`L3-EXPORT-1`), renderer,
  biblioteca de PDF, cliente HTTP. "Passou para uma API do core" só encerra a análise quando
  você sabe o que essa API faz com o valor.
- **Parâmetro que escolhe uma implementação** (formato, tipo, plugin, classe, ação) e é
  validado só pelo tipo (`PARAM_ALPHA`, `PARAM_ALPHANUMEXT`, `PARAM_PLUGIN`): enumere os valores
  **válidos** que o site aceita, não só os inválidos. O risco quase nunca é o valor que dá erro;
  é o valor válido que a interface não oferece e que o código nunca previu.
- **"O core faz igual" só refuta com o mesmo dado.** Mostrar que um arquivo do core usa o mesmo
  padrão não basta: confira se o core passa pelo mesmo caminho um dado equivalente (mesma
  origem, mesmo escape). O padrão pode ser seguro no core e perigoso no plugin porque o plugin
  entrega um valor diferente.
- **Refutar o enquadramento não é refutar o defeito.** Se o candidato chegou com a regra, a
  severidade ou o cenário errados, mas a leitura confirma um defeito no mesmo trecho,
  reenquadre (outra regra, outro tipo, outro cenário) em vez de descartar.

## Como reportar

- **Seja conservador.** Reporte só quando tiver certeza — da exploitabilidade, para
  `security`; do cenário de falha ou da regra descumprida, para os demais tipos. Na dúvida,
  não reporte — um relatório com 3 achados reais vale mais que um com 20 duvidosos.
- **Severidade** pelo impacto real, não pela teoria:
  - `critical` — não autenticado consegue executar código, ler dado de qualquer usuário ou
    destruir dados.
  - `high` — usuário autenticado escala privilégio, lê/altera dado de outro usuário.
  - `medium` — exige capability incomum ou condições específicas, mas atinge outros usuários.
  - `low` — impacto limitado ao próprio usuário, ou exige papel já confiável (professor/admin
    com `RISK_XSS`), ou é lacuna de defesa em profundidade sem caminho de exploração provado.
  - `info` — sem caminho de exploração; higiene ou boa prática.
- **Quem explora importa — mas quem é a VÍTIMA importa mais.** Em Moodle, professor e admin
  são papéis confiáveis por design, e exigir papel elevado para *plantar* o ataque reduz a
  severidade em **cerca de um nível** — nunca a limita a `low`.
  - O desconto **não se aplica** quando o payload executa na sessão de *outra pessoa*. XSS
    armazenado que um professor planta e que roda no navegador de estudantes continua `high`:
    "professor é confiável" significa confiável para não ser malicioso, o que jamais dispensa
    o plugin de limpar na saída. Se um manager ou admin também puder abrir a página, há
    escalada de privilégio e a severidade sobe, não desce.
  - O servidor e a rede interna também são vítimas fora do curso. Requisição de saída que o
    professor faz o servidor disparar contornando `curlsecurityblockedhosts` (SSRF), leitura
    de arquivo do servidor, trabalho que prende um processo web por minutos: o desconto de um
    nível vale, o teto em `low` não. Referência: SSRF cego plantado e disparado por professor
    editor → **`medium`** (`L3-EXPORT-1`).
  - Rebaixe para `low` apenas quando o impacto ficar contido em quem já tinha o privilégio
    (o próprio autor), ou quando faltar caminho de execução comprovado.
  - Referência de calibragem: descrição de item entregue crua ao DOM e injetada como HTML
    vivo, autorável por professor e executada em estudantes → **`high`**, não `low`.
- **Severidade de achados que não são de segurança.** A fronteira entre `low` e `info` é a
  que decide o A+, então aplique esta régua à risca:
  - `low` — existe um **cenário concreto de falha** (entrada ou configuração real → resultado
    errado, funcionalidade quebrada, dado perdido ou incoerente), **ou** o código contorna
    uma API do core que o próprio core exige para aquilo (Camada 4, regras `L4-API-*`),
    **ou** descumpre a Privacy API (`L4-PRIV-1`). Configuração errada do próprio professor
    conta como cenário real se o plugin aceita salvá-la.
  - `info` — higiene sem cenário de falha: código morto, fragilidade hipotética a uma mudança
    futura, ausência de testes, estilo de montagem de HTML que hoje está correto.
  - `medium` só em `code_quality`, e só quando o defeito desliga por completo uma
    funcionalidade principal para todo mundo numa configuração comum (`L4-BUG-1`). `high` e
    `critical` são só para `security`: perda de dado de outros usuários é `security`/
    `data_loss`, não `code_quality` alto.
- Não reporte estilo de formatação nem PHPDoc — PHPCS e moodlecheck cobrem isso. Texto fixo
  visível ao usuário não é estilo: é `L4-HYG-1`.
