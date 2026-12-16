# Fase 1 — Tracker UTM: Sublimando no Yampi

Branch: `fase1-yampi-sublimando` (a partir da `main`, commit `b040da7b`).
Nada aqui foi para produção. Não houve deploy, webhook criado na
Yampi, nem envio a clientes. Esta fase só prepara código e
documentação, para revisão do Enedi antes de qualquer merge.

## O que mudou

| Arquivo | O que mudou |
|---|---|
| `main.py` | Novo `POST /webhook/yampi`; novas colunas em `vendas` (`fbclid`, `ad_id`, `order_created_at`, `atualizado_em`); índice único parcial para upsert da Yampi; tabela nova `ads_spend` (desenho da fase 2, sem sincronização); dashboard com `por_status` e `por_campanha_geral`. Nada do que já existia foi removido. |
| `yampi_utils.py` | Novo. Lógica pura da Yampi, sem Flask e sem banco: extrair UTMs/metadata, mapear status, validar HMAC, converter datas, extrair pedido. |
| `tests/test_yampi_webhook.py` | Novo. 17 testes unitários de `yampi_utils.py` (não importam `main.py` nem o banco). |
| `tests/fixtures/yampi_order_*.json` | Novo. 4 fixtures baseadas no exemplo oficial da Yampi, adaptadas para a Sublimando, com dados de teste. |
| `docs/fase1-yampi.md` | Este arquivo. |

## Como o payload da Yampi funciona (confirmado)

Fontes:
- Documentação oficial Yampi, "Visão Geral" de webhooks:
  https://docs.yampi.com.br/api-reference/introduction-webhook
- Central de ajuda Yampi, "Como usar Metadata e UTMs na Yampi?":
  https://help.yampi.com.br/pt-BR/articles/12166025-como-usar-metadata-e-utms-na-yampi
- Trackzeira, "Webhook da Yampi":
  https://trackzeira.com/docs/webhooks/yampi
- Whapi, "Yampi WhatsApp Integration":
  https://whapi.cloud/blog/yampi-whatsapp-integration

Formato confirmado:
- `POST` com JSON `{"event", "time", "merchant": {"id", "alias"}, "resource": {...}}`.
- Eventos oficiais: `order.created`, `order.updated`, `order.paid`,
  `order.status.updated`. A Whapi lista ainda
  `transaction.payment.refused`, `cart.reminder` e
  `order.cancellation` (6 eventos no total).
- `resource.number` é o número do pedido e vira `order_id`
  (fallback: `resource.id`). A Whapi usa `resource.number` como
  identificador do pedido.
- `resource.value_total` já vem em reais (exemplo oficial: `199.90`).
  **Não dividir por 100**, diferente de Kiwify/TheMembers, que
  mandam centavos.
- Cliente em `resource.customer.data`: `name`, `first_name`,
  `last_name`, `email`, `phone.full_number`.
- Produto em `resource.items.data[]`: `sku.data.title`,
  `price`, `item_sku`, `quantity`. Com vários itens, os títulos
  são juntados com ", ".
- Datas em `resource.created_at` / `updated_at` como objeto
  `{"date": "2025-01-01 12:00:00.000000", "timezone": "America/Sao_Paulo"}`.
- UTMs: chegam direto em `resource.utm_source`, `utm_medium`,
  `utm_campaign`, `utm_content`, `utm_term` (podem vir `null`).
  Só `utm_source` e `utm_campaign` aparecem no painel da Yampi;
  as outras também são capturadas, mas não aparecem no painel.
- Metadata: só vale na URL de checkout (não na URL da loja) e
  chega em `resource.metadata.data` como lista
  `[{key, value}]`. Os dados de metadata são incluídos
  automaticamente em qualquer webhook `order.*`.
- Assinatura: HMAC-SHA256 do corpo bruto, no header
  `x-yampi-hmac-sha256`. O exemplo da Whapi usa base64. O código
  aceita base64 e hexadecimal.
- A Yampi espera resposta 2xx em até 5 segundos.

### Mapeamento de status (implementado)

| Evento / alias | Status gravado | Sobrescreve status anterior? |
|---|---|---|
| `order.paid` | `pago` | Sim |
| `order.created` | `criado` | Sim |
| `transaction.payment.refused` | `recusado` | Sim |
| `order.cancellation` | `cancelado` | Sim |
| `order.updated` / `order.status.updated` com alias financeiro (`paid`, `waiting_payment`, `refused`, `cancelled`, `refunded`, `chargeback`, `expired`) | status do alias | Sim |
| `order.status.updated` com alias de entrega (`shipped`, `delivered`, `in_transit`, `processing`) | `enviado` / `entregue` / ... | **Não** — só atualiza o `payload_raw`, para um pedido pago não deixar de ser pago |
| `order.status.updated` sem alias | `atualizado` | Não |
| `cart.reminder` | — | Não grava nada, responde 200 para a Yampi não reenviar |

### O que NÃO foi confirmado e precisa de um pedido real

Marque estes itens na validação com um pedido real da Sublimando
(ver "Validação com pedido real" abaixo). O código trata todos
eles de forma defensiva (vira string vazia ou mantém o status),
mas nenhum deles apareceu no exemplo oficial:

1. **fbclid / fbc / fbp no payload.** Não aparecem no exemplo
   oficial. O código procura `fbclid`, `fbc` e `fbp` em metadata
   (`metadata[fbclid]`) e em campo direto do resource. Se a
   Sublimando não mandar `metadata[fbclid]` no link de checkout,
   o campo fica vazio — e a atribuição passa a depender só das
   UTMs, que é o caminho confirmado.
2. **Reembolso e chargeback como evento próprio.** A lista
   oficial só tem `order.created`, `order.updated`, `order.paid`
   e `order.status.updated`. O código aceita os aliases
   `refunded` / `chargeback` dentro de `order.status.updated`
   (fixture `yampi_order_status_updated_refund.json` é
   **hipotética** e está marcada como tal no próprio arquivo).
3. **Formato exato da assinatura (base64 ou hex).** A Whapi usa
   base64; o código aceita os dois.
4. **Se `value_total` pode vir em centavos em algum caso.**
   O exemplo oficial mostra reais. Se um pedido real trouxer
   valor 100x maior que o esperado, é esse o ponto a conferir.
5. **Se o app ainda está no ar.** O `/health` em
   `https://performance.programagestarbem.com.br/health` **não
   respondeu em 10 segundos** no teste de 13/12/2026 (curl,
   HTTP 000) e, numa segunda tentativa por leitura de página,
   voltou 403 do provedor de acesso. **Não verificado:** não dá
   para afirmar que o app está no ar nem que está fora do ar.
   Antes do deploy desta fase, confirmar no Railway se o serviço
   `tracker-vendas` está rodando e qual `DATABASE_URL` ele usa.
   O acesso direto ao Neon a partir desta máquina já tinha
   falhado antes (SSL), então o banco **não** foi conferido aqui.

## Upsert (sem duplicar venda)

Índice criado no `init_db()` (só para a Yampi, para não quebrar
as linhas antigas de Kiwify/TheMembers):

```sql
CREATE UNIQUE INDEX IF NOT EXISTS ux_vendas_yampi_order
ON vendas (plataforma, order_id)
WHERE plataforma = 'yampi' AND order_id <> '' AND order_id IS NOT NULL;
```

O webhook faz `INSERT ... ON CONFLICT (plataforma, order_id) ...
DO UPDATE`. Na atualização:
- `valor`, `status` (só se for financeiro), `payload_raw` e
  `atualizado_em` sempre sobrescrevem;
- `produto`, `cliente_*`, UTMs, `fbclid`, `ad_id` e
  `order_created_at` só sobrescrevem se o valor novo não for
  vazio (preserva a UTM do primeiro toque);
- `criado_em` nunca muda.
- A resposta traz `"acao": "criado"` ou `"atualizado"`.

Colunas novas em `vendas` (via `ALTER TABLE ... ADD COLUMN IF
NOT EXISTS`, porque `CREATE TABLE IF NOT EXISTS` não adiciona
coluna em tabela que já existe):
`fbclid TEXT`, `ad_id TEXT`, `order_created_at TIMESTAMP`,
`atualizado_em TIMESTAMP`.

## Padrão de UTM para os anúncios da Sublimando (fase 1 e 2)

Usar nas URLs da loja / do checkout da Sublimando, em todos os
anúncios do Meta. Padrão definitivo, definido em 16/12/2026:

`utm_source=facebook&utm_medium=cpc&utm_campaign={{campaign.name}}&utm_content={{ad.name}}&utm_term={{ad.id}}`

- `utm_source=facebook` (ou `instagram`, conforme o posicionamento)
- `utm_medium=cpc`
- `utm_campaign=<nome exato da campanha no Meta>` — é por ele que
  o dashboard agrupa e que a fase 2 vai juntar com o gasto.
- `utm_content={{ad.name}}` — o NOME do anúncio/criativo, nunca o
  ID. É por ele que o dashboard mostra o top 10 de criativos, e é
  dele que a página da Sublimando lê a primeira palavra para
  montar as frases do botão do WhatsApp, da origem do lead no CRM
  e do pixel. Se chegar número no utm_content, nada casa e tudo
  cai na mensagem geral. NUNCA trocar utm_content para {{ad.id}}.
- `utm_term={{ad.id}}` — o ID do anúncio. É por ele que o tracker
  liga a venda ao anúncio (join por anúncio), com fallback para
  utm_content numérico só em anúncios antigos que ainda usam
  utm_content={{ad.id}}.

Para ligar a venda ao anúncio com certeza, mesmo sem `fbclid`,
o ID vai no `utm_term` (ex.: `utm_term=120212345678901234`).

Se a Sublimando quiser `fbclid`, é preciso passar
`metadata[fbclid]` no link de checkout (a Yampi só aceita
`metadata` na URL de checkout, não na URL da loja). Isso ainda
precisa ser validado com um pedido real.

## Dashboard — o que mudou

Sem remover nada do que já existia. Adicionado:
- **Por Status:** tabela com `status`, quantidade e receita, no
  período filtrado (hoje / 7d / 30d / tudo). Mostra `pago`,
  `criado`, `recusado`, `reembolsado`, `chargeback`, etc.
- **Por Campanha — todos os status:** tabela com `utm_campaign`,
  quantidade, receita paga e receita total. A tabela antiga
  "Por Campanha" continua mostrando só vendas pagas.
- Novas consultas `por_status` e `por_campanha_geral` em
  `dashboard()`, passadas para o template.

## Tabela ads_spend (fase 2 — só o desenho)

```sql
CREATE TABLE IF NOT EXISTS ads_spend (
  id SERIAL PRIMARY KEY,
  data DATE NOT NULL,
  ad_account_id TEXT, ad_account_name TEXT,
  campaign_id TEXT, campaign_name TEXT,
  adset_id TEXT, adset_name TEXT,
  ad_id TEXT, ad_name TEXT,
  gasto NUMERIC(12,2) DEFAULT 0,
  impressoes BIGINT DEFAULT 0,
  cliques BIGINT DEFAULT 0,
  vendas_meta INTEGER DEFAULT 0,
  receita_meta NUMERIC(12,2) DEFAULT 0,
  criado_em TIMESTAMP DEFAULT NOW(),
  atualizado_em TIMESTAMP DEFAULT NOW()
);
-- indice unico (data, ad_account_id, ad_id)
```

Junção com `vendas` na fase 2: por dia (`ads_spend.data` =
`vendas.criado_em::date`, ou melhor, `order_created_at::date`)
e por campanha/anúncio (`ads_spend.campaign_name` =
`vendas.utm_campaign` e `ads_spend.ad_id` = `vendas.ad_id` ou
`utm_term` numérico, com fallback para `utm_content` numérico).
Por isso o padrão de UTM acima importa: se `utm_campaign` não
for o nome exato da campanha, a junção não acha a venda.

**Não implementado nesta fase:** sincronização do Meta Ads
(leitura de gasto/impressões/cliques por campanha/anúncio e
gravação em `ads_spend`), cálculo de ROAS/CPA no dashboard,
nem postback CAPI. Ver "O que falta para a fase 2".

## Como testar (sem produção)

Pré-requisito: o app precisa estar rodando com `DATABASE_URL`
apontando para um banco de teste (nunca o Neon de produção
sem revisão) e `YAMPI_WEBHOOK_SECRET` configurado, ou sem ele
para o modo de teste (o app registra aviso e aceita).

### 1. Testes unitários (já rodados)

```bash
python3 -m unittest discover -s tests -v
```

Resultado nesta entrega: **17 testes, todos passaram**
(`tests/test_yampi_webhook.py`). Eles testam só `yampi_utils.py`
e não importam `main.py` nem o banco — o `main.py` chama
`init_db()` na importação, então testar o app inteiro exige
banco. Ver "O que NÃO foi testado" abaixo.

### 2. Testar o webhook com curl (depois do deploy em teste)

Substitua `https://SEU-APP-EM-TESTE` pela URL do ambiente de
teste e use uma das fixtures:

```bash
# Pedido criado -> deve responder {"ok": true, "acao": "criado", "status": "criado"}
curl -X POST https://SEU-APP-EM-TESTE/webhook/yampi \
  -H 'Content-Type: application/json' \
  --data @tests/fixtures/yampi_order_created.json

# Mesmo pedido, agora pago -> deve responder "acao": "atualizado", "status": "pago"
# e NÃO criar uma segunda linha em vendas (conferir no dashboard / debug)
curl -X POST https://SEU-APP-EM-TESTE/webhook/yampi \
  -H 'Content-Type: application/json' \
  --data @tests/fixtures/yampi_order_paid.json

# Pagamento recusado (outro pedido) -> "status": "recusado"
curl -X POST https://SEU-APP-EM-TESTE/webhook/yampi \
  -H 'Content-Type: application/json' \
  --data @tests/fixtures/yampi_order_refused.json
```

Com `YAMPI_WEBHOOK_SECRET` configurado, o teste precisa da
assinatura. Gerar com Python (o segredo é o da Yampi, nunca
vai para o chat ou para o código):

```bash
python3 -c "
import hmac, hashlib, base64
raw = open('tests/fixtures/yampi_order_paid.json','rb').read()
sig = base64.b64encode(hmac.new(b'SEU-SEGREDO', raw, hashlib.sha256).digest()).decode()
print(sig)
"
curl -X POST https://SEU-APP-EM-TESTE/webhook/yampi \
  -H 'Content-Type: application/json' \
  -H 'x-yampi-hmac-sha256: <assinatura gerada acima>' \
  --data @tests/fixtures/yampi_order_paid.json
```

Sem assinatura (ou com assinatura errada) e com o segredo
configurado, a resposta deve ser 401 `{"ok": false, "erro":
"assinatura invalida"}`.

### 3. Conferir no dashboard

Abrir `/dashboard?token=<DASHBOARD_TOKEN>&periodo=7d` e conferir:
- "Por Status" mostra `criado`, `pago` e `recusado` com as
  quantidades certas;
- o pedido `123456789012` aparece **uma vez** em "Últimas
  vendas", como pago, com R$ 199,90;
- "Por Campanha — todos os status" mostra
  `sublimando-blackfriday-2026` com a receita paga.

## O que cadastrar na Yampi (só depois da revisão e do deploy)

Não cadastrar antes de revisar o PR e de o app estar no ar em
produção. Passos:

1. No painel da Yampi: **Configurações → Webhooks → Novo Webhook**.
2. Nome: `Tracker UTM - Sublimando` (ou o nome que a equipe usa).
3. URL: `https://performance.programagestarbem.com.br/webhook/yampi`
   (confirmar o domínio final do app em produção; hoje o
   `BASE_URL` padrão do código é esse).
4. Eventos (marcar todos, como recomenda a Trackzeira):
   - Pedido criado (`order.created`)
   - Pedido aprovado (`order.paid`)
   - Status do pedido atualizado (`order.status.updated`)
   - Opcional, se a Yampi mostrar: `order.updated`,
     `transaction.payment.refused`, `order.cancellation`.
   Não marcar `cart.reminder` para este endpoint — o código
   ignora, mas não há motivo para receber carrinho abandonado
   aqui.
5. Copiar a **chave secreta** que a Yampi gerar e colocar como
   variável de ambiente `YAMPI_WEBHOOK_SECRET` no Railway
   (nunca no código, no chat ou em log).
6. Fazer um pedido real de teste na Sublimando e conferir no
   dashboard se a venda entrou com UTM, status e valor certos.

## Validação com pedido real (checklist)

- [ ] Pedido real da Sublimando com UTMs no link: a venda entrou
      com `utm_source`, `utm_campaign` e `utm_content` certos?
- [ ] `fbclid` veio no payload? Se sim, de onde (metadata ou
      campo direto)? Se não, decidir se vale passar
      `metadata[fbclid]` no checkout.
- [ ] `value_total` veio em reais (ex.: 199.90) e não em centavos?
- [ ] Reembolso/chargeback: como chegou (evento? alias?)?
- [ ] Pedido que muda de status (criado → pago): virou uma
      linha só, com status atualizado?
- [ ] Assinatura HMAC: com o segredo configurado, a Yampi
      conseguiu entregar (200) ou voltou 401?

## O que NÃO foi testado (limitação desta entrega)

1. **O app Flask inteiro não foi executado localmente.**
   O `main.py` chama `init_db()` na importação e precisa de
   `DATABASE_URL` e do Neon. Um clone local do repositório
   falhou numa checagem de risco de execução, então o trabalho
   foi feito via leitura de texto e via API do GitHub, sem rodar
   o código do repositório na máquina. A sintaxe foi conferida
   com `python3 -m py_compile` (só análise, sem executar) e os
   testes unitários cobrem só `yampi_utils.py`. O teste de
   integração (Flask + Postgres + fixtures via curl) ainda
   precisa ser feito num ambiente de teste, antes do deploy.
2. **O banco Neon não foi acessado.** O `init_db()` com as
   colunas e índices novos nunca rodou contra o Neon aqui.
   O `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` e o índice
   único parcial precisam rodar uma vez no primeiro boot após
   o deploy — se houver linhas antigas da Yampi com `order_id`
   duplicado (não deveria haver, porque não existia webhook da
   Yampi), a criação do índice falha e o app não sobe. Conferir
   os logs do Railway no deploy.
3. **O app em produção não foi verificado como no ar**
   (ver item 5 de "O que NÃO foi confirmado").
4. **Nenhum pedido real da Yampi foi recebido.** Tudo foi
   validado contra a documentação oficial e as fixtures.

## O que falta para a fase 2

1. Confirmar que o app está no ar no Railway e qual
   `DATABASE_URL` ele usa.
2. Deploy desta branch (após revisão) e cadastro do webhook na
   Yampi, com o checklist de pedido real acima.
3. Sincronização do Meta Ads: ler gasto, impressões, cliques,
   vendas e receita por dia/conta/campanha/conjunto/anúncio
   (Meta Ads API) e gravar em `ads_spend` com upsert por
   `(data, ad_account_id, ad_id)`. Contas da Sublimando no Meta:
   CA 01 - SUBLIMANDO - PARANÁ, CA 03 - SUBLIMANDO e
   CA 02 - SUBLIMANDO - SANTA CATARINA.
4. Dashboard fase 2: por campanha/anúncio, gasto, receita do
   checkout, ROAS real (`receita_paga / gasto`), CPA real
   (`gasto / vendas pagas`) e divergência
   (`vendas_meta - vendas checkout`).
5. Padronizar as UTMs em todos os anúncios ativos da Sublimando
   conforme o padrão acima, antes de comparar os números.
6. Opcional, depois: postback de Purchase para o Meta via
   Conversions API (CAPI) a partir das vendas pagas da Yampi,
   com `fbclid`/e-mail com hash — só depois que o `fbclid`
   for confirmado num pedido real.
