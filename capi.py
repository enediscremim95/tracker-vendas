"""Fase 3 — envio de Purchase via Meta Conversions API (CAPI).

Logica pura + envio HTTP, sem Flask e sem depender do app inteiro:
da para testar sem subir o app e sem token real. O main.py importa
daqui e chama `process_purchase` quando o webhook da Yampi marca
um pedido como pago. Ver docs/fase3-capi.md.

Como funciona (estilo UTM Fire: disparo rapido no pagamento):
  webhook Yampi order.paid -> venda salva -> `process_purchase`
  -> POST https://graph.facebook.com/{versao}/{dataset_id}/events
  com um evento Purchase.

Regras:
- So envia quando houver fbclid OU email OU telefone. Sem nenhum
  dos tres, o evento nao teria como ser atribuido: pula e registra
  `pulado`, sem erro.
- Idempotencia em dois niveis:
  1. `event_id` deterministico (`purchase-<order_id>`): o Meta
     deduplica (event_name, event_id) por 48h, inclusive contra o
     Pixel do navegador, se ele usar o mesmo eventID.
  2. Tabela `capi_events` (plataforma, order_id, event_name) unica:
     um pedido pago reenviado pela Yampi nao dispara de novo.
- Hash: email e telefone sao normalizados e passados por SHA256
  (hex, minusculo) antes de ir para o Meta. `fbc` e `fbp` vao crus,
  sem hash: hashear quebra a atribuicao.
- `fbc` e montado a partir do fbclid como
  `fb.1.<event_time em ms>.<fbclid>`. Se o valor ja vier no formato
  `fb.1....`, usa como esta.
- Falha do CAPI nunca quebra o webhook: quem chama deve capturar
  a excecao e so registrar o erro (o main.py faz isso). Aqui o
  `process_purchase` registra `erro` em `capi_events` e devolve
  o status, sem levantar, exceto erro de banco.
- Sem segredos no codigo: token e dataset id vem de variaveis de
  ambiente (ver `CapiConfig.from_env`). Sem token ou sem dataset
  id configurados, o envio fica desabilitado e o webhook segue
  normal, com status `desabilitado`.
- Nenhum evento real e enviado em teste: os testes usam um sender
  falso ou mockam `urllib.request.urlopen`. Nunca apontar os
  testes para graph.facebook.com.

Token: gerar em Events Manager -> dataset -> Settings ->
Conversions API -> Generate access token. O token e especifico
do dataset (pixel); nao e o mesmo token de leitura do sync
(META_ACCESS_TOKEN, fase 2) e nao vai no codigo nem no repo.
"""
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

DEFAULT_API_VERSION = "v26.0"
EVENT_NAME = "Purchase"


# ── Normalizacao e hash ───────────────────────────────────────────────────────

def sha256_hex(value):
    """SHA256 hex (minusculo) de um texto ja normalizado."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_email(email):
    """Email: tira espacos e passa para minusculo, antes do hash."""
    return (email or "").strip().lower()


def hash_email(email):
    """Email normalizado + SHA256. '' quando nao ha email."""
    email = normalize_email(email)
    return sha256_hex(email) if email else ""


def normalize_phone(phone):
    """Telefone: so digitos, com DDD e codigo do pais.

    - Remove tudo que nao e digito.
    - Numero brasileiro com 10 ou 11 digitos (DDD + numero) ganha
      o 55 na frente.
    - Numero que ja vem com 55 (12 ou 13 digitos) fica como esta.
    - Qualquer outro formato: devolve so os digitos, sem inventar
      codigo de pais.
    """
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) in (10, 11):
        return "55" + digits
    return digits


def hash_phone(phone):
    """Telefone normalizado + SHA256. '' quando nao ha telefone."""
    phone = normalize_phone(phone)
    return sha256_hex(phone) if phone else ""


def build_fbc(fbclid, event_time):
    """Monta o `fbc` a partir do fbclid.

    Formato do Meta: `fb.1.<timestamp em ms>.<fbclid>`.
    Se o valor ja vier nesse formato, usa como esta.
    Retorna '' sem fbclid.
    """
    fbclid = (fbclid or "").strip()
    if not fbclid:
        return ""
    if fbclid.startswith("fb."):
        return fbclid
    try:
        millis = int(event_time) * 1000
    except (TypeError, ValueError):
        millis = int(time.time()) * 1000
    return f"fb.1.{millis}.{fbclid}"


def event_id_for(order_id):
    """event_id deterministico por pedido. Mesmo id no Pixel e no
    servidor faz o Meta contar a compra uma vez so."""
    return f"purchase-{order_id}"


# ── Decisao de envio ──────────────────────────────────────────────────────────

def has_match_data(venda):
    """True quando ha ao menos um dado de correspondencia: fbclid,
    email ou telefone. Sem nenhum, nao vale enviar."""
    return bool(
        (venda.get("fbclid") or "").strip()
        or (venda.get("cliente_email") or "").strip()
        or (venda.get("cliente_telefone") or "").strip()
    )


def should_send(venda):
    """Decide se o pedido pode ir para o CAPI.

    Exige: order_id, status pago, valor maior que zero e ao menos
    um dado de correspondencia (fbclid, email ou telefone).
    Retorna (pode_enviar, motivo). Motivo vazio quando pode enviar.
    """
    if not (venda.get("order_id") or "").strip():
        return False, "sem order_id"
    if (venda.get("status") or "").strip().lower() != "pago":
        return False, f"status nao e pago: {venda.get('status') or ''}"
    try:
        valor = float(venda.get("valor") or 0)
    except (TypeError, ValueError):
        return False, "valor invalido"
    if valor <= 0:
        return False, "valor zero ou negativo"
    if not has_match_data(venda):
        return False, "sem fbclid, email ou telefone"
    return True, ""


# ── Montagem do evento ────────────────────────────────────────────────────────

def build_purchase_event(venda, event_time=None):
    """Monta o dict de um evento Purchase no formato da CAPI.

    venda: dict com order_id, valor, moeda, cliente_email,
    cliente_telefone, fbclid, fbp (opcional), ad_id (opcional).
    event_time: unix em segundos; padrao agora. O Meta rejeita
    evento com mais de 7 dias, entao nao usar a data de criacao
    do pedido aqui: o pagamento acabou de acontecer.
    """
    event_time = int(event_time or time.time())
    order_id = str(venda.get("order_id"))
    try:
        valor = round(float(venda.get("valor") or 0), 2)
    except (TypeError, ValueError):
        valor = 0.0
    moeda = (venda.get("moeda") or "BRL").strip().upper() or "BRL"

    user_data = {}
    fbc = build_fbc(venda.get("fbclid"), event_time)
    if fbc:
        user_data["fbc"] = fbc
    fbp = (venda.get("fbp") or "").strip()
    if fbp:
        user_data["fbp"] = fbp
    em = hash_email(venda.get("cliente_email"))
    if em:
        user_data["em"] = [em]
    ph = hash_phone(venda.get("cliente_telefone"))
    if ph:
        user_data["ph"] = [ph]

    event = {
        "event_name": EVENT_NAME,
        "event_time": event_time,
        "event_id": event_id_for(order_id),
        "action_source": "website",
        "user_data": user_data,
        "custom_data": {
            "currency": moeda,
            "value": valor,
            "order_id": order_id,
        },
    }
    # ad_id, quando existir, ajuda a ligar a venda ao anuncio no
    # dashboard; nao e campo padrao da CAPI, vai como conteudo.
    ad_id = (venda.get("ad_id") or "").strip()
    if ad_id:
        event["custom_data"]["content_ids"] = [ad_id]
        event["custom_data"]["content_type"] = "product"
    return event


# ── Config ────────────────────────────────────────────────────────────────────

class CapiConfig:
    """Config do CAPI lida do ambiente, sem segredo no codigo.

    META_CAPI_ACCESS_TOKEN: token gerado no Events Manager do
      dataset (obrigatorio para enviar).
    META_PIXEL_ID: id do dataset/pixel (obrigatorio). Aceita o
      alias META_DATASET_ID; se os dois existirem, vale
      META_PIXEL_ID.
    META_CAPI_TEST_EVENT_CODE: opcional, codigo de Test Events
      do Events Manager. Com ele, o evento so aparece na aba
      Test Events, nao conta como conversao real.
    META_API_VERSION: opcional, padrao v26.0.
    """

    def __init__(self, access_token="", pixel_id="", test_event_code="", api_version=DEFAULT_API_VERSION):
        self.access_token = (access_token or "").strip()
        self.pixel_id = (pixel_id or "").strip()
        self.test_event_code = (test_event_code or "").strip()
        self.api_version = (api_version or DEFAULT_API_VERSION).strip() or DEFAULT_API_VERSION

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        return cls(
            access_token=env.get("META_CAPI_ACCESS_TOKEN", ""),
            pixel_id=env.get("META_PIXEL_ID", "") or env.get("META_DATASET_ID", ""),
            test_event_code=env.get("META_CAPI_TEST_EVENT_CODE", ""),
            api_version=env.get("META_API_VERSION", DEFAULT_API_VERSION),
        )

    @property
    def enabled(self):
        return bool(self.access_token and self.pixel_id)

    @property
    def disabled_reason(self):
        if not self.access_token and not self.pixel_id:
            return "sem META_CAPI_ACCESS_TOKEN e sem META_PIXEL_ID"
        if not self.access_token:
            return "sem META_CAPI_ACCESS_TOKEN"
        return "sem META_PIXEL_ID"


# ── Envio HTTP ────────────────────────────────────────────────────────────────

def send_purchase_event(event, config, urlopen=None):
    """POST de um evento Purchase para a CAPI.

    Retorna (ok, resposta): ok True quando o Meta devolveu
    events_received >= 1. Levanta ValueError sem config, e
    RuntimeError com a mensagem do Meta quando a API responde
    erro (ex.: token invalido, dataset errado). Nao faz retry:
    quem chama decide se registra `erro` e segue.
    `urlopen` existe so para os testes mockarem a rede.
    """
    if not config.enabled:
        raise ValueError(f"CAPI desabilitado: {config.disabled_reason}")
    url = f"https://graph.facebook.com/{config.api_version}/{config.pixel_id}/events"
    body = {"data": [event]}
    if config.test_event_code:
        body["test_event_code"] = config.test_event_code
    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config.access_token}",
        },
        method="POST",
    )
    opener = urlopen or urllib.request.urlopen
    try:
        with opener(req, timeout=30) as resp:
            resposta = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            detalhe = json.loads(e.read().decode("utf-8"))
        except Exception:
            detalhe = {"erro_http": e.code}
        erro = (detalhe.get("error") or {}).get("message") or str(detalhe)
        raise RuntimeError(f"Meta CAPI HTTP {e.code}: {erro}")
    recebidos = int(resposta.get("events_received") or 0)
    return recebidos >= 1, resposta


# ── Orquestracao (webhook -> CAPI, com idempotencia no banco) ─────────────────

def ensure_capi_table(cur):
    """Cria a tabela de auditoria/idempotencia do CAPI, se nao existir."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS capi_events (
            id                   SERIAL PRIMARY KEY,
            plataforma           TEXT NOT NULL DEFAULT 'yampi',
            order_id             TEXT NOT NULL,
            event_name           TEXT NOT NULL DEFAULT 'Purchase',
            event_id             TEXT NOT NULL,
            status               TEXT NOT NULL DEFAULT 'enviado',
            meta_events_received INTEGER,
            meta_messages        TEXT,
            response_raw         TEXT,
            tentativas           INTEGER DEFAULT 1,
            criado_em            TIMESTAMP DEFAULT NOW(),
            atualizado_em        TIMESTAMP DEFAULT NOW(),
            UNIQUE (plataforma, order_id, event_name)
        )
    """)


def ja_enviado(cur, plataforma, order_id):
    """True quando esse pedido ja tem um Purchase enviado com sucesso."""
    cur.execute(
        "SELECT 1 FROM capi_events WHERE plataforma=%s AND order_id=%s"
        " AND event_name=%s AND status='enviado' LIMIT 1",
        (plataforma, str(order_id), EVENT_NAME),
    )
    return cur.fetchone() is not None


def registrar_capi(cur, plataforma, order_id, event_id, status, resposta=None, recebidos=None):
    """Grava ou atualiza a linha de auditoria do pedido. `status`:
    enviado, pulado, erro ou desabilitado."""
    mensagens = None
    if isinstance(resposta, dict):
        mensagens = "; ".join(
            str(m.get("message") or m) for m in (resposta.get("messages") or [])
            if isinstance(m, dict) or m
        ) or None
    cur.execute("""
        INSERT INTO capi_events
          (plataforma, order_id, event_name, event_id, status,
           meta_events_received, meta_messages, response_raw, atualizado_em)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,NOW())
        ON CONFLICT (plataforma, order_id, event_name) DO UPDATE SET
          event_id = EXCLUDED.event_id,
          status = EXCLUDED.status,
          meta_events_received = EXCLUDED.meta_events_received,
          meta_messages = EXCLUDED.meta_messages,
          response_raw = EXCLUDED.response_raw,
          tentativas = capi_events.tentativas + 1,
          atualizado_em = NOW()
    """, (
        plataforma, str(order_id), EVENT_NAME, event_id, status,
        recebidos,
        mensagens,
        json.dumps(resposta, ensure_ascii=False) if resposta is not None else None,
    ))


def process_purchase(conn, venda, config=None, sender=None, event_time=None):
    """Dispara o Purchase do CAPI para uma venda paga, com idempotencia.

    conn: conexao psycopg2 (o main.py passa a conexao do webhook).
    venda: dict da linha de vendas (order_id, status, valor, moeda,
      cliente_email, cliente_telefone, fbclid, fbp, ad_id).
    config: CapiConfig; padrao le do ambiente.
    sender: funcao (evento, config) -> (ok, resposta); padrao
      `send_purchase_event`. Os testes passam um sender falso.
    Retorna dict {status, motivo, event_id, events_received} onde
    status e um de: enviado, pulado, erro, desabilitado, duplicado.
    Nunca levanta por falha do Meta: registra `erro` e devolve.
    """
    config = config or CapiConfig.from_env()
    sender = sender or send_purchase_event
    plataforma = (venda.get("plataforma") or "yampi").strip() or "yampi"
    order_id = str(venda.get("order_id") or "")
    event_id = event_id_for(order_id) if order_id else ""
    resultado = {"status": "erro", "motivo": "", "event_id": event_id, "events_received": 0}
    with conn.cursor() as cur:
        ensure_capi_table(cur)
        if ja_enviado(cur, plataforma, order_id):
            resultado.update(status="duplicado", motivo="pedido ja enviado ao CAPI")
            conn.commit()
            return resultado
        pode, motivo = should_send(venda)
        if not pode:
            registrar_capi(cur, plataforma, order_id, event_id, "pulado")
            conn.commit()
            resultado.update(status="pulado", motivo=motivo)
            return resultado
        if not config.enabled:
            registrar_capi(cur, plataforma, order_id, event_id, "desabilitado")
            conn.commit()
            resultado.update(status="desabilitado", motivo=config.disabled_reason)
            return resultado
        evento = build_purchase_event(venda, event_time=event_time)
        try:
            ok, resposta = sender(evento, config)
        except Exception as e:
            registrar_capi(cur, plataforma, order_id, event_id, "erro",
                           resposta={"erro": str(e)})
            conn.commit()
            resultado.update(status="erro", motivo=str(e))
            return resultado
        if ok:
            recebidos = int((resposta or {}).get("events_received") or 0)
            registrar_capi(cur, plataforma, order_id, event_id, "enviado",
                           resposta=resposta, recebidos=recebidos)
            conn.commit()
            resultado.update(status="enviado", motivo="", events_received=recebidos)
        else:
            registrar_capi(cur, plataforma, order_id, event_id, "erro", resposta=resposta)
            conn.commit()
            resultado.update(status="erro", motivo=f"Meta nao confirmou recebimento: {resposta}")
        return resultado
