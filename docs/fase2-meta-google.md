# Fase 2 — Tracker UTM: gasto do Meta e do Google (substituto do Windsor, só leitura)

Branch: `fase2-meta-google` (a partir da `main`, merge f88fe49b da fase 1).
Nada aqui foi para produção. Não houve deploy, nenhum token real foi
criado ou usado, nenhum webhook foi cadastrado, nada foi enviado a
clientes e nenhum dinheiro foi movido. Esta fase só prepara código,
documentação e testes, para revisão do Enedi antes de qualquer merge.

## Resumo

O Windsor.ai perdeu a autenticação do Facebook em 13/12/2026 e parou
de atualizar 18 contas. O Enedi provavelmente não vai mais usar o
Windsor, e não vai pagar o Ryze AI (US$ 89/mês no plano Paid Ads AI
Autopilot). A fase 2 monta a leitura de métricas dentro do próprio
tracker, sem mensalidade nova: o gasto do Meta e do Google vai para
a tabela `ads_spend`, e o dashboard compara gasto com a receita do
checkout que já entra por webhook (Yampi, Kiwify, TheMembers).

## O que mudou

| Arquivo | O que mudou |
|---|---|
| `ads_common.py` | Novo. Lógica pura, sem Flask, sem banco e sem rede: parse de Insights do Meta, parse de GAQL do Google, ROAS, CPA, divergência e chaves de join. |
| `sync_meta.py` | Novo. Script separado de sync do Meta (Graph API /insights, level=ad, time_increment=1). Somente leitura. |
| `sync_google.py` | Novo. Script separado de sync do Google (REST searchStream, GAQL). Somente leitura. |
| `main.py` | `ads_spend` ganha `plataforma`, `moeda`, `conversoes`, `valor_conversoes` e índice único `(plataforma, data, ad_account_id, ad_id)`. Dashboard ganha Por Conta, Por Campanha (gasto x receita) e Por Anúncio (top 20), com ROAS, CPA e divergência. Nada do que existia foi removido. |
| `config/meta_accounts.json` | Novo. As 55 contas verificadas em 14/12/2026, classificadas. Sem segredos. |
| `.github/workflows/sync-ads.yml` | **Não entrou no PR:** o GitHub App não tem permissão para enviar arquivos de workflow (403). O arquivo está em `~/workspace/tracker-fase2/sync-ads.yml` para revisão e precisa ser adicionado manualmente via web do GitHub, em `.github/workflows/sync-ads.yml`, depois do merge. |
| `tests/test_fase2_sync.py` | Novo. 9 testes unitários de `ads_common`. |
| `tests/fixtures/meta_insights_ad*.json`, `google_gaql_ad.json` | Novos. Fixtures baseadas em linhas reais do Meta (conta Sublimando PR, 12-13/12/2026) e em GAQL padrão do Google. |
| `tests/integration_fase2.py` | Novo. Teste de integração com Postgres de teste. |
| `docs/fase2-meta-google.md` | Este arquivo. |

## Por que o sync não usa o meta-ads-cli do Muse

O `meta-ads-cli` funciona no chat porque o token é gerenciado pelo
Hatch. Esse token não pode ser exportado para o Railway nem para o
GitHub Actions. O sync precisa do próprio token do Meta, criado no
Business Manager (ver "O que falta: Meta"). O mesmo vale para o
Google: precisa de OAuth próprio (ver "O que falta: Google").

## Meta — como funciona

Endpoint: `GET https://graph.facebook.com/{versao}/act_<id>/insights`
com `level=ad`, `time_increment=1`, `time_range` e os campos
`campaign_id, campaign_name, adset_id, adset_name, ad_id, ad_name,
spend, impressions, clicks, actions, action_values`.

Validado em 14/12/2026 na conta CA 01 - SUBLIMANDO - PARANÁ
(825857545712992), últimos 7 dias, via meta-ads-cli: o Meta devolve
uma linha por dia e por anúncio, com `date_start`, `amount_spent`
em moeda da conta, `impressions` e `clicks` como texto, e `actions`
com a contagem por tipo. Exemplo real: anúncio "kit padrinho -
carrossel", 12/12, R$ 23,25, 1.819 impressões, 40 cliques.

Regra de compra (documentada em `ads_common.py`): `actions` traz
CONTAGEM, não receita. A receita vem de `action_values`. A contagem
usa `omni_purchase` primeiro; se não vier, usa
`offsite_conversion.fb_pixel_purchase`, depois
`onsite_conversion.purchase`, depois `purchase`. Tipos diferentes
não são somados, para não contar a mesma venda duas vezes.
`vendas_meta` e `receita_meta` ficam com 0 quando não há compra,
o que é normal em campanhas de topo de funil.

Versão da API: padrão `v26.0`, configurável por `META_API_VERSION`.
Escopos do token: `ads_read` + `read_insights`. Somente leitura:
o script só faz GET em /insights, nunca cria, pausa ou edita nada.

### Contas do Meta — o que foi verificado em 14/12/2026

Total: 55 contas. Classificação completa em
`config/meta_accounts.json`.

- **Incluídas no sync (38):** `is_ads_mcp_enabled=true` E
  `is_queryable=true`. Começa pelas 3 da Sublimando, todas BRL:
  CA 01 - SUBLIMANDO - PARANÁ (825857545712992),
  CA 03 - SUBLIMANDO (1374787310199290),
  CA 02 - SUBLIMANDO - SANTA CATARINA (3959117031022226).
  As outras 35 estão listadas no config, com moeda de cada uma
  (BRL, USD, EUR e GBP — moeda NÃO é convertida no dashboard).
- **Fora do sync via Muse (12 com is_queryable=true, mas
  is_ads_mcp_enabled=false):** CA02 - G-Bem, Angela Zaparolli,
  CA01 - QUALY USA, CA01 - IOT, CA01 - G-Bem (364696166509605),
  CA03 - G-Bem, CA - FRANCHISING - Bendito Ponto, CA2 - DFORTES
  CLINIC, CA1 - Dentuga, CA 01 - GN Auto, CA01 - IMOB - A e
  BM - Enedi Scremim CA01 - pré pago. O Muse não pode usar essas
  contas via meta-ads-cli. O sync direto pela Meta API com System
  User Token PODE conseguir ler algumas, se o Business Manager
  der acesso ao system user — verificar conta por conta, não
  assumir. GN Auto e IMOB-A são contas próprias do Enedi, então
  vale conferir primeiro essas duas.
- **Fora de qualquer leitura (5, is_queryable=false):** Alex
  Andrade - 1 e Alex Andrade - Lançamentos (UNSETTLED, erro
  desconhecido), WhatsApp Ad Account (CLOSED), CA 02 - PIZZARIA
  (UNSETTLED) e Los Loccos Pinhais (DISABLED, sinalizada por
  atividade incomum). Não chamar `ads_get_ad_entities` para elas.

## Google — como funciona (sem Ryze, sem custo de API)

A API do Google Ads em si não custa nada; o custo é a aprovação
e a manutenção. Fonte oficial: Google for Developers, "Developer
token" e "Access levels and permissible use", lidas em 14/12/2026.

- **Developer token foi aposentado em 09/09/2026.** Não é mais
  necessário pedir developer token, e ele é ignorado se enviado.
  O acesso agora pertence ao projeto no Google Cloud.
- **Níveis de acesso do projeto Cloud:** Test (só contas de
  teste, 15.000 ops/dia), Explorer (teste + produção, 2.880
  ops/dia em produção), Basic (15.000 ops/dia, precisa de
  verificação de marca) e Standard (ilimitado, auditoria de
  ~10 dias úteis). Para um sync diário de leitura, Explorer
  já é suficiente no começo: 1 operação GAQL por conta por dia.
- **Autenticação:** projeto Cloud com Google Ads API ativada,
  OAuth 2.0 Desktop com escopo
  `https://www.googleapis.com/auth/adwords`, refresh token gerado
  uma vez. O script usa a API REST (`searchStream`) com GAQL,
  sem a biblioteca `google-ads`, para não pesar a instalação.
- **GAQL usada:** `campaign.id/name, ad_group.id/name,
  ad_group_ad.ad.id/name, customer.id/descriptive_name,
  metrics.cost_micros/impressions/clicks/conversions/
  conversions_value, segments.date FROM ad_group_ad WHERE
  segments.date BETWEEN ... AND ...`. Custo vem em micros
  (dividir por 1.000.000). `login-customer-id` é o MCC, com
  10 dígitos sem hífen, só quando as contas são acessadas via MCC.

## O que falta: Meta (checklist)

- [ ] Criar um System User no Business Manager (Business
      Settings → Users → System Users), papel Employee.
- [ ] Dar ao system user acesso de Advertiser (leitura) nas
      contas que vão entrar no sync, começando pelas 3 da
      Sublimando. Se o app do Meta pedir, criar/selecionar o
      app com o produto Marketing API.
- [ ] Gerar o token do system user com escopos `ads_read` e
      `read_insights`. Token de system user não expira salvo
      revogação. Guardar no gerenciador de senhas, nunca no
      código, no chat ou em log.
- [ ] Configurar no Railway (ou no GitHub Actions, ver abaixo):
      `META_ACCESS_TOKEN` e, opcional, `META_AD_ACCOUNTS`
      (padrão: as 3 da Sublimando) e `META_API_VERSION`.
- [ ] Rodar `python3 sync_meta.py --days 7` e conferir no
      dashboard se o gasto das 3 contas apareceu.

## O que falta: Google (checklist)

- [ ] **ID da MCC e IDs das contas.** Hoje não há nenhum ID
      de conta Google Ads registrado aqui. O Enedi precisa
      informar: o ID da MCC (formato 123-456-7890, guardar
      sem hífen) e a lista de contas de clientes que entram
      no sync. Sem isso, o sync do Google não tem para onde
      apontar. O Google Ads do Enedi segue não conectado
      (Ryze AI `not_connected`, verificado em 14/12/2026).
- [ ] Criar (ou escolher) um projeto no Google Cloud, ativar
      a Google Ads API e pedir acesso **Explorer** na página
      Google Ads API Overview do Cloud Console. Test dá só
      conta de teste e não serve para produção.
- [ ] Criar credenciais OAuth 2.0 Desktop (`client_id` e
      `client_secret`), com o usuário do Enedi como test user
      se o app estiver em Testing, e gerar o `refresh_token`
      uma vez com o escopo `adwords`.
- [ ] Dar ao usuário do OAuth acesso **somente leitura** nas
      contas do Google Ads (o sync só lê; o papel de leitura
      é a proteção real contra escrita acidental).
- [ ] Configurar como secrets: `GADS_CLIENT_ID`,
      `GADS_CLIENT_SECRET`, `GADS_REFRESH_TOKEN`,
      `GADS_CUSTOMER_IDS` (10 dígitos, sem hífen, separados
      por vírgula) e `GADS_LOGIN_CUSTOMER_ID` (MCC, se houver).
- [ ] Rodar `python3 sync_google.py --days 7` e conferir no
      dashboard se o gasto do Google apareceu por conta.

## Dashboard fase 2 — o que mudou

Sem remover nada do que já existia. Adicionado, com o filtro de
período já existente (hoje / 7d / 30d / tudo):

- **Gasto por conta — Meta e Google:** plataforma, conta,
  moeda, gasto, impressões, cliques e vendas do Meta.
- **Por campanha — gasto x receita do checkout:** gasto,
  receita paga, ROAS real (`receita_paga / gasto`), CPA real
  (`gasto / vendas_pagas`) e divergência (`vendas_meta −
  vendas_checkout`). O join com vendas é por
  `utm_campaign = campaign_name`.
- **Por anúncio — top 20 por gasto:** mesmo cálculo, com join
  por `ad_id` exato, ou `utm_term` numérico (= ad_id no padrão
  novo) quando a venda não tem `ad_id`, com fallback para
  `utm_content` numérico (anúncios antigos).

Regras que o dashboard segue: moeda não é convertida (totais
só fazem sentido dentro da mesma moeda); ROAS e CPA ficam em
branco quando não há gasto ou não há venda paga; a divergência
pode ser negativa (checkout marcou mais vendas que o Meta, ou
o Meta atribuiu vendas que o checkout ainda não confirmou).

## Padrão de UTM (vale para Meta e Google)

Padrão definitivo da Sublimando, definido em 16/12/2026:

`utm_source=facebook&utm_medium=cpc&utm_campaign={{campaign.name}}&utm_content={{ad.name}}&utm_term={{ad.id}}`

- `utm_source=facebook` ou `google`, conforme a plataforma.
- `utm_medium=cpc`.
- `utm_campaign=<nome exato da campanha>` — é por ele que o
  dashboard junta gasto e receita no nível de campanha.
- `utm_content={{ad.name}}` — o NOME do anúncio, nunca o ID. A
  página da Sublimando lê o nome para montar as frases do botão
  do WhatsApp, da origem do lead no CRM e do pixel; se chegar
  número, tudo cai na mensagem geral. NUNCA trocar para {{ad.id}}.
- `utm_term={{ad.id}}` — o ID do anúncio. É por ele que o
  dashboard junta no nível de anúncio. Anúncios antigos com
  `utm_content` numérico continuam ligando pelo fallback.
- Para o Google, o `utm_term` com o ID do anúncio precisa
  estar na URL final ou no modelo de acompanhamento da conta.
  Sem isso, o join cai para o nível de campanha, que continua
  funcionando, mas sem detalhe por anúncio.

## Como testar (sem produção)

Pré-requisito: banco Postgres de teste, nunca o Neon de produção.

```bash
python3 -m unittest discover -s tests -v
# 34 testes: 21 da fase 1 + 13 da fase 2. Todos precisam passar.

# Sync Meta em teste, sem rede do Meta (fetch mockado no teste
# de integração) e sem gravar em produção:
DRY_RUN=1 META_ACCESS_TOKEN=teste DATABASE_URL=... python3 sync_meta.py --days 7
```

Teste de integração (`tests/integration_fase2.py`, com o venv do
tracker-test): sobe Postgres de teste, sobe o Flask, roda o
sync do Meta com fixtures, insere 1 linha Google e 1 venda paga,
e confere o dashboard. Resultado nesta entrega: **tudo passou**
(ver "O que foi testado").

## Agendamento (sem VPS)

Arquivo `sync-ads.yml` (adicionar manualmente após o merge, ver tabela acima): todo dia às 06h de São Paulo
(cron `0 9 * * *` UTC) e com disparo manual. O job do Google só
roda se `GADS_REFRESH_TOKEN` estiver configurado. Secrets no
repositório, nunca no código. Alternativa: cron no Railway, se
o plano permitir; a VPS da Hostinger não foi usada para isso.

## O que foi testado

- **Unitários:** `python3 -m unittest discover -s tests -v` —
  **26 testes, todos passaram** (17 da fase 1 + 9 da fase 2).
  Cobrem parse de Insights do Meta com e sem compra, não
  duplicação de compra entre tipos de ação, parse de GAQL do
  Google, ROAS, CPA, divergência e chaves de join.
- **Sintaxe:** `python3 -m py_compile main.py ads_common.py
  sync_meta.py sync_google.py` — OK.
- **Integração:** `tests/integration_fase2.py` com Postgres de
  teste — **tudo passou**: app subiu, sync do Meta com fixture
  gravou 2 linhas (R$ 23,25 + R$ 20,33), re-sync não duplicou,
  1 linha Google gravada, dashboard 200 com "Gasto por conta",
  "Por campanha", "Por anúncio", ROAS 4,59x da campanha do kit
  padrinho (R$ 199,90 / R$ 43,58).
- **Bug achado e corrigido no teste:** o UPSERT do sync usava
  `'meta'` fixo na coluna `plataforma`, então a linha do Google
  entrava como Meta. Corrigido para `%(plataforma)s` e o teste
  passou. Outro bug corrigido antes: `actions` do Meta traz
  contagem, não receita; a receita vem de `action_values`.
- **Não testado:** chamada real à Meta Marketing API com
  System User Token (não existe token aqui), chamada real à
  Google Ads API (contas e OAuth não existem aqui), deploy em
  produção e /health (não respondeu em 30s em 13/12/2026).

## O que falta para a fase 2 ficar no ar

1. Revisão e merge deste PR.
2. Meta: criar o System User Token (checklist acima) e rodar
   o sync nas 3 contas da Sublimando.
3. Google: informar MCC e IDs das contas, criar o projeto
   Cloud + OAuth + acesso Explorer, e rodar o sync.
4. Deploy da main no Railway e confirmação do /health.
5. Expandir o sync para as outras 35 contas usáveis, depois
   de validar as 3 da Sublimando.
6. Padronizar UTMs nos anúncios ativos (Meta e Google)
   conforme o padrão acima, antes de comparar os números.
7. Opcional, depois: postback CAPI, só depois que o `fbclid`
   for confirmado num pedido real da Yampi.
