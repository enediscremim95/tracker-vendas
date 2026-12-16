# Fase 3 — Tracker UTM: envio rápido de Purchase via Meta Conversions API (CAPI)

Branch: `fase3-capi-purchase` (a partir da `main`, merge 202a38b da fase 2).
Nada aqui foi para produção. Não houve deploy, nenhum token real foi
criado ou usado, nenhum evento real foi enviado ao Meta, nenhum webhook
foi cadastrado e nenhum dinheiro foi movido. Esta fase só prepara código,
documentação e testes, para revisão do Enedi antes de qualquer merge.

## Resumo

O webhook da Yampi já salva a venda quando o pedido é pago (fase 1),
mas o Meta só fica sabendo da compra se o Pixel do navegador disparar,
e esse sinal se perde com bloqueador, iOS e falha de rede. A fase 3
acrescenta o disparo do lado do servidor, estilo UTM Fire: assim que o
webhook marca o pedido como pago, o tracker envia um evento `Purchase`
para a Meta Conversions API, com o `fbclid` (fbc), o `fbp`, o email e o
telefone com hash SHA256, o valor, a moeda e o `order_id`.

## O que mudou

| Arquivo | O que mudou |
|---|---|
| `capi.py` | Novo. Lógica pura do CAPI + envio HTTP (só stdlib, sem dependência nova): normalização e hash SHA256 de email/telefone, montagem do `fbc`, decisão de envio, montagem do evento Purchase, config por env, POST para a Graph API e orquestração com idempotência (`process_purchase`). |
| `main.py` | `vendas` ganha `fbp` e `cliente_telefone` (ALTER para bancos antigos). `init_db` cria a tabela `capi_events`. O webhook `/webhook/yampi`, depois de salvar um pedido com status `pago`, chama o CAPI com a linha já mesclada no banco e devolve `"capi": "enviado\|pulado\|erro\|desabilitado\|duplicado"` na resposta. Falha do CAPI nunca quebra o webhook: registra o erro e responde 200 com a venda salva. |
| `yampi_utils.py` | `parse_yampi_order` passa a devolver `fbp` e `cliente_telefone` (de `customer.phone.full_number`). `extract_utms_yampi` extrai `fbp` de metadata ou campo direto. Nada do que existia mudou de comportamento. |
| `tests/test_capi.py` | Novo. 32 testes unitários de `capi.py` (hash, fbc, decisão de envio, montagem do evento, config, POST mockado, `process_purchase` com banco falso). |
| `tests/integration_fase3.py` | Novo. Teste de integração com Postgres de teste e test_client do Flask, com o sender do CAPI mockado (nenhum evento real sai para o Meta). |
| `docs/fase3-capi.md` | Este arquivo. |
| `requirements.txt` | Sem mudança: o envio usa só `urllib` da biblioteca padrão. |

## Como funciona

```
Yampi order.paid
  -> POST /webhook/yampi (HMAC, upsert, sem duplicar — fase 1)
  -> status pago? não -> fim (criado, recusado, reembolso e envio não disparam)
  -> sim -> process_purchase()
       -> já enviado? (capi_events) -> duplicado, não envia de novo
       -> sem fbclid, email ou telefone? -> pulado, registra e não envia
       -> sem token ou sem dataset id? -> desabilitado, registra e não envia
       -> POST https://graph.facebook.com/v26.0/{dataset_id}/events
          {"data": [{event_name: "Purchase", event_time, event_id,
                      action_source: "website", user_data, custom_data}],
           "test_event_code": "..." (só com META_CAPI_TEST_EVENT_CODE)}
       -> Meta confirmou events_received >= 1? enviado : erro
```

### O evento enviado

```json
{
  "event_name": "Purchase",
  "event_time": 1797444619,
  "event_id": "purchase-123456789012",
  "action_source": "website",
  "user_data": {
    "fbc": "fb.1.1797444619000.FBCLID_TESTE_123",
    "fbp": "fb.1.1700000000000.123456789",
    "em": ["<sha256 do email em minusculo>"],
    "ph": ["<sha256 do telefone so com digitos e codigo do pais>"]
  },
  "custom_data": {
    "currency": "BRL",
    "value": 199.9,
    "order_id": "123456789012",
    "content_ids": ["<ad_id, quando existir>"],
    "content_type": "product"
  }
}
```

### Regras que valem

- **Só pago dispara.** Pedido criado, recusado, reembolsado, cancelado
  ou com status de entrega não envia nada. Reembolso não manda evento
  de estorno nesta fase (ver "O que falta").
- **Só envia com dado de correspondência.** Exige ao menos um de fbclid,
  email ou telefone, além de `order_id` e valor maior que zero. Sem
  nenhum dos três, o evento não teria como ser atribuído: pula.
- **Idempotência em dois níveis.** `event_id` determinístico
  (`purchase-<order_id>`): o Meta deduplica `(event_name, event_id)`
  por 48h, inclusive contra o Pixel do navegador se ele usar o mesmo
  `eventID`. E a tabela `capi_events` tem índice único
  `(plataforma, order_id, event_name)`: um pedido pago reenviado pela
  Yampi não dispara de novo (resposta `capi: duplicado`).
- **Hash certo.** Email: tira espaços, passa para minúsculo, SHA256.
  Telefone: só dígitos, número brasileiro de 10 ou 11 dígitos ganha o
  55 na frente, SHA256. `fbc` e `fbp` vão crus, sem hash: hashear
  quebra a atribuição. Email e telefone em texto nunca vão no evento.
- **`fbc` a partir do fbclid.** Formato do Meta:
  `fb.1.<event_time em ms>.<fbclid>`. Se o valor já vier nesse formato,
  usa como está.
- **`event_time` é a hora do pagamento**, não a data de criação do
  pedido. O Meta rejeita evento com mais de 7 dias, por isso não se
  usa `order_created_at` aqui.
- **Falha não quebra a venda.** Erro de rede, token inválido ou
  `events_received: 0` viram `capi_events.status = 'erro'` (com a
  mensagem do Meta em `response_raw`) e o webhook responde 200. Não
  há retry automático nesta fase: o pedido fica marcado como `erro`
  para reenvio manual depois (ver "O que falta").
- **Sem segredos no código.** Token e dataset id só por variável de
  ambiente. Sem eles, o envio fica desabilitado e o webhook segue
  normal.

### Tabela `capi_events` (auditoria)

| Coluna | Uso |
|---|---|
| `plataforma, order_id, event_name` | Chave única: um Purchase por pedido |
| `event_id` | `purchase-<order_id>`, o mesmo que vai para o Meta |
| `status` | `enviado`, `pulado`, `erro`, `desabilitado` |
| `meta_events_received` | O que o Meta confirmou (1 quando deu certo) |
| `meta_messages`, `response_raw` | Resposta do Meta / mensagem de erro |
| `tentativas` | Quantas vezes o pedido passou pelo `process_purchase` |
| `criado_em`, `atualizado_em` | Auditoria |

Consulta útil em produção:
`SELECT status, COUNT(*) FROM capi_events GROUP BY status;`

## Configuração (variáveis de ambiente)

| Variável | Obrigatória | O que é |
|---|---|---|
| `META_CAPI_ACCESS_TOKEN` | Sim, para enviar | Token gerado no Events Manager do dataset (ver abaixo). Não é o token de leitura do sync da fase 2 (`META_ACCESS_TOKEN`). |
| `META_PIXEL_ID` | Sim, para enviar | ID do dataset/pixel da Sublimando no Events Manager. Aceita o alias `META_DATASET_ID`. |
| `META_CAPI_TEST_EVENT_CODE` | Não | Código da aba Test Events do Events Manager. Com ele, o evento só aparece em Test Events e não conta como conversão real. Usar no primeiro teste real. |
| `META_API_VERSION` | Não | Padrão `v26.0` (mesma da fase 2). |

## Testes (16/12/2026, banco de teste, sem Meta real)

Rodar a partir da raiz do repo, com o venv do tracker-test:

```
~/workspace/tracker-test/venv/bin/python -m unittest discover -s tests -v
~/workspace/tracker-test/venv/bin/python tests/integration_fase3.py
~/workspace/tracker-test/venv/bin/python tests/integration_fase2.py
```

Resultado:

- **Unitários: 66 testes, todos passando.** 21 da fase 1 (webhook Yampi),
  13 da fase 2 (sync Meta/Google) e 32 novos da fase 3 (`tests/test_capi.py`).
  Fase 1 e 2 ganharam 4 testes cada em 16/12/2026, na atualização para o
  padrão novo de UTM da Sublimando (utm_term={{ad.id}}, utm_content={{ad.name}}).
  O envio HTTP é mockado com um `urlopen` falso; nenhum teste chama
  `graph.facebook.com`.
- **Integração fase 3: 30 checks, todos passando.** Postgres de teste
  (pgserver), Flask via test_client, sender do CAPI mockado. Cenários:
  criado não dispara; pago envia 1 vez com `fbc`, email e telefone com
  hash e valor 199,90 BRL; pago reenviado não duplica (`duplicado`);
  pago sem fbclid/email/telefone é `pulado`; sender falhando mantém o
  webhook em 200, salva a venda e marca `erro`; sem token/dataset é
  `desabilitado`; dashboard continua 200.
- **Integração fase 2: TUDO PASSOU** (sem regressão no sync nem no
  dashboard com o `main.py` novo).

## O que falta para ligar em produção

Nada desta fase depende de código novo; falta só configuração e
validação com dados reais, nesta ordem:

1. **Dataset/pixel da Sublimando.** Confirmar no Events Manager qual é
   o dataset (pixel) que recebe as compras da loja da Sublimando e
   anotar o ID numérico. É o `META_PIXEL_ID`.
2. **Token do CAPI.** No Events Manager, abrir o dataset, ir em
   Settings, em Conversions API clicar em Generate access token e
   copiar na hora (o Meta só mostra uma vez). É o
   `META_CAPI_ACCESS_TOKEN`. Guardar no Railway como variável de
   ambiente (e no cofre), nunca no código nem no repo. Não é o mesmo
   token do sync da fase 2.
3. **Configurar as variáveis no Railway.** `META_CAPI_ACCESS_TOKEN`,
   `META_PIXEL_ID` e, no primeiro teste, `META_CAPI_TEST_EVENT_CODE`
   (código da aba Test Events do mesmo dataset).
4. **Deploy.** O deploy em produção segue não confirmado: o `/health`
   em `https://performance.programagestarbem.com.br/health` deu timeout
   de 30s em 16/12/2026 às 15h07. Antes de ligar o CAPI, confirmar que
   o deploy da fase 2 está no ar e o `/health` responde (pendência
   anterior, fora desta fase).
5. **Teste real com test_event_code.** Fazer um pedido de teste na loja
   (ou aguardar uma venda real) com o código de Test Events ativo e
   conferir na aba Test Events do Events Manager: o evento Purchase
   tem que aparecer com `event_id = purchase-<order_id>`, valor e
   moeda certos e Event Match Quality aceitável. Só depois tirar o
   `META_CAPI_TEST_EVENT_CODE` para o evento passar a contar.
6. **Conferir a atribuição.** Depois das primeiras vendas reais,
   comparar no Gerenciador de Anúncios se as compras do CAPI aparecem
   e se não há duplicação com o Pixel (o `event_id` igual evita a
   duplicação, mas só um pedido real com Pixel ativo confirma).
7. **Confirmar fbclid e fbp no payload real.** O fbclid e o fbp ainda
   não foram confirmados num pedido real da Yampi (pendência da fase 1:
   a documentação oficial não mostra esses campos). Se o pedido real
   não trouxer fbclid, o evento ainda vai com email + telefone, mas a
   atribuição ao anúncio fica mais fraca. Se a Yampi não mandar nem
   fbclid nem fbp, vale avaliar capturar `_fbc`/`_fbp` na loja e mandar
   como metadata do checkout. Enquanto isso, pedidos sem nenhum dos
   três dados ficam como `pulado` em `capi_events` e dá para contar
   quantos são com `SELECT COUNT(*) FROM capi_events WHERE status='pulado'`.

## O que esta fase não faz (de propósito)

- **Sem retry automático.** Pedido com `status='erro'` não é reenviado
  sozinho. Um reenvio manual (script ou endpoint) fica para uma próxima
  fase, se o volume de erros justificar.
- **Sem evento de reembolso/estorno.** Quando um pedido pago é
  reembolsado, nenhum evento é enviado ao Meta. O CAPI aceitaria um
  evento de refund, mas isso precisa de decisão (qual evento, qual
  valor) e fica fora desta fase.
- **Sem dedup com o Pixel garantida na prática.** O `event_id` é o
  mesmo que o Pixel usaria (`purchase-<order_id>`), mas o Pixel da
  loja hoje não envia `eventID`. Enquanto o Pixel não mandar o mesmo
  ID, não há dedup entre navegador e servidor; há só a idempotência
  do lado do tracker (um envio por pedido).
- **Sem envio para Kiwify/TheMembers.** O disparo só existe no webhook
  da Yampi (Sublimando). Os outros webhooks não mudaram.
- **Sem mudança no dashboard.** O `capi_events` não aparece no
  dashboard; a auditoria é por SQL (ver acima).
