"""Fase 3 — teste de integracao (banco de teste, sem producao, sem Meta real).

Sobe Postgres de teste (pgserver), importa o Flask da branch fase 3
(main.py chama init_db na importacao), e usa o test_client do Flask
para POSTar o webhook da Yampi. O envio ao Meta e mockado: o sender
do CAPI e substituido por um falso que so registra o evento e devolve
{"events_received": 1}. Nenhum evento real sai para graph.facebook.com.

Cenarios:
  1. Pedido criado -> sem CAPI (so pago dispara), 1 linha em vendas.
  2. Mesmo pedido pago -> CAPI enviado 1 vez, capi_events=enviado,
     vendas com fbclid, fbp e telefone salvos.
  3. Pedido pago reenviado -> sem duplicar: sender chamado 1 vez no
     total, capi_events continua com 1 linha, resposta capi=duplicado.
  4. Pedido pago sem fbclid/email/telefone -> pulado, sender nao chamado.
  5. Pedido pago com sender falhando -> webhook continua 200, venda
     salva, capi_events=erro (o CAPI nao quebra a venda).
  6. Sem token/dataset no ambiente -> desabilitado, sender nao chamado.
  7. Dashboard continua 200.

Rodar com o venv do tracker-test:
  ~/workspace/tracker-test/venv/bin/python tests/integration_fase3.py
"""
import base64
import copy
import hashlib
import hmac
import json
import os
import sys

WORK = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, WORK)

import pgserver
import psycopg2

SECRET = "segredo-teste-fase3"
TOKEN = "token-teste-fase3"

# Postgres de teste, banco proprio da fase 3.
srv = pgserver.get_server("/tmp/tracker-fase3-pgdata")
uri = srv.get_uri()
print("PG:", uri)
conn = psycopg2.connect(uri)
conn.autocommit = True
cur = conn.cursor()
cur.execute("DROP DATABASE IF EXISTS tracker_fase3")
cur.execute("CREATE DATABASE tracker_fase3")
conn.close()

DB_URL = uri.replace("/postgres?", "/tracker_fase3?", 1)
os.environ["DATABASE_URL"] = DB_URL
os.environ["DASHBOARD_TOKEN"] = TOKEN
os.environ["YAMPI_WEBHOOK_SECRET"] = SECRET
os.environ["META_CAPI_ACCESS_TOKEN"] = "token-capi-falso"
os.environ["META_PIXEL_ID"] = "123456789012345"

import capi as capi_modulo  # noqa: E402
import main  # noqa: E402  (init_db roda na importacao)

ok = True


def check(name, cond, detail=""):
    global ok
    print(("PASS" if cond else "FAIL"), "-", name, detail)
    ok = ok and bool(cond)
    return cond


def sign(raw):
    return base64.b64encode(
        hmac.new(SECRET.encode(), raw, hashlib.sha256).digest()
    ).decode()


def post_yampi(client, payload):
    raw = json.dumps(payload).encode()
    return client.post(
        "/webhook/yampi",
        data=raw,
        content_type="application/json",
        headers={"x-yampi-hmac-sha256": sign(raw)},
    )


def load_fixture(name):
    with open(os.path.join(WORK, "tests", "fixtures", name), encoding="utf-8") as f:
        return json.load(f)


def db_rows(sql, params=None):
    db = psycopg2.connect(DB_URL)
    c = db.cursor()
    c.execute(sql, params or ())
    rows = c.fetchall()
    db.close()
    return rows


# Sender falso do CAPI: registra o evento, nao chama o Meta.
enviados = []


def sender_falso(evento, config):
    enviados.append(evento)
    return True, {"events_received": 1, "messages": [], "fbtrace_id": "teste-fase3"}


capi_modulo.send_purchase_event = sender_falso
client = main.app.test_client()

try:
    # 1. Pedido criado: salva, sem CAPI.
    criado = load_fixture("yampi_order_created.json")
    resp = post_yampi(client, criado)
    check("criado -> 200/criado", resp.status_code == 200 and resp.json["acao"] == "criado", str(resp.json))
    check("criado sem campo capi na resposta", "capi" not in resp.json, str(resp.json))
    check("sender nao chamado no criado", len(enviados) == 0)
    check("1 linha em vendas apos criado", db_rows("SELECT COUNT(*) FROM vendas")[0][0] == 1)

    # 2. Mesmo pedido pago: CAPI enviado 1 vez.
    pago = load_fixture("yampi_order_paid.json")
    resp = post_yampi(client, pago)
    check("pago -> 200/atualizado/capi=enviado",
          resp.status_code == 200 and resp.json["acao"] == "atualizado"
          and resp.json.get("capi") == "enviado", str(resp.json))
    check("sender chamado 1 vez", len(enviados) == 1, f"enviados={len(enviados)}")
    evento = enviados[0]
    check("evento Purchase com event_id do pedido",
          evento["event_name"] == "Purchase" and evento["event_id"] == "purchase-123456789012",
          str(evento.get("event_id")))
    check("evento com valor 199.90 BRL",
          evento["custom_data"]["value"] == 199.9 and evento["custom_data"]["currency"] == "BRL",
          str(evento["custom_data"]))
    check("fbc montado a partir do fbclid da fixture",
          evento["user_data"].get("fbc", "").endswith(".FBCLID_TESTE_123"),
          str(evento["user_data"]))
    check("email com hash SHA256, nao em texto",
          evento["user_data"]["em"] == [hashlib.sha256(b"teste@exemplo.com").hexdigest()],
          str(evento["user_data"].get("em")))
    check("telefone com hash SHA256 (55 + DDD)",
          evento["user_data"]["ph"] == [hashlib.sha256(b"5541999999999").hexdigest()],
          str(evento["user_data"].get("ph")))
    check("email em texto nao aparece no evento",
          "teste@exemplo.com" not in json.dumps(evento))
    linhas = db_rows("SELECT status, fbclid, cliente_telefone, cliente_email FROM vendas WHERE order_id='123456789012'")
    check("venda salva como pago com fbclid e telefone",
          linhas[0] == ("pago", "FBCLID_TESTE_123", "5541999999999", "teste@exemplo.com"),
          str(linhas))
    capi_linhas = db_rows("SELECT plataforma, order_id, event_name, status, meta_events_received FROM capi_events")
    check("capi_events tem 1 linha enviado com events_received=1",
          capi_linhas == [("yampi", "123456789012", "Purchase", "enviado", 1)],
          str(capi_linhas))

    # 3. Pedido pago reenviado: nao duplica.
    resp = post_yampi(client, pago)
    check("pago reenviado -> 200/capi=duplicado",
          resp.status_code == 200 and resp.json.get("capi") == "duplicado", str(resp.json))
    check("sender continua com 1 chamada", len(enviados) == 1)
    check("capi_events continua com 1 linha",
          db_rows("SELECT COUNT(*) FROM capi_events")[0][0] == 1)
    check("vendas continua com 1 linha para o pedido",
          db_rows("SELECT COUNT(*) FROM vendas WHERE order_id='123456789012'")[0][0] == 1)

    # 4. Pedido pago sem nenhum dado de correspondencia: pulado.
    sem_dados = load_fixture("yampi_order_paid.json")
    sem_dados["resource"]["number"] = 123456789099
    sem_dados["resource"]["metadata"] = {"data": []}
    sem_dados["resource"]["customer"] = {"data": {"name": "Sem Dados", "email": "", "phone": {}}}
    resp = post_yampi(client, sem_dados)
    check("pago sem dados -> 200/capi=pulado",
          resp.status_code == 200 and resp.json.get("capi") == "pulado", str(resp.json))
    check("sender nao chamado para o pedido sem dados", len(enviados) == 1)
    check("capi_events marca pulado para o pedido sem dados",
          db_rows("SELECT status FROM capi_events WHERE order_id='123456789099'")[0][0] == "pulado")

    # 5. Sender falhando: webhook continua 200, venda salva, erro registrado.
    def sender_falho(evento, config):
        raise RuntimeError("Meta CAPI HTTP 400: token invalido")

    capi_modulo.send_purchase_event = sender_falho
    com_erro = load_fixture("yampi_order_paid.json")
    com_erro["resource"]["number"] = 123456789100
    resp = post_yampi(client, com_erro)
    check("pago com CAPI falhando -> 200 mesmo assim",
          resp.status_code == 200 and resp.json.get("ok") is True, str(resp.json))
    check("resposta marca capi=erro",
          resp.json.get("capi") == "erro", str(resp.json))
    check("venda salva mesmo com CAPI falhando",
          db_rows("SELECT status FROM vendas WHERE order_id='123456789100'")[0][0] == "pago")
    check("capi_events marca erro",
          db_rows("SELECT status FROM capi_events WHERE order_id='123456789100'")[0][0] == "erro")
    capi_modulo.send_purchase_event = sender_falso

    # 6. Sem token/dataset: desabilitado, nada enviado.
    os.environ.pop("META_CAPI_ACCESS_TOKEN", None)
    os.environ.pop("META_PIXEL_ID", None)
    sem_config = load_fixture("yampi_order_paid.json")
    sem_config["resource"]["number"] = 123456789101
    resp = post_yampi(client, sem_config)
    check("pago sem config CAPI -> 200/capi=desabilitado",
          resp.status_code == 200 and resp.json.get("capi") == "desabilitado", str(resp.json))
    check("sender nao chamado sem config", len(enviados) == 1)
    check("capi_events marca desabilitado",
          db_rows("SELECT status FROM capi_events WHERE order_id='123456789101'")[0][0] == "desabilitado")
    os.environ["META_CAPI_ACCESS_TOKEN"] = "token-capi-falso"
    os.environ["META_PIXEL_ID"] = "123456789012345"

    # 7. Dashboard continua 200.
    resp = client.get(f"/dashboard?token={TOKEN}&periodo=30d")
    check("dashboard -> 200", resp.status_code == 200)
    html = resp.data.decode()
    check("dashboard mostra o pedido pago (cliente no feed)",
          "Cliente Teste" in html and "R$" in html)
finally:
    srv.cleanup()

print("RESULTADO GERAL:", "TUDO PASSOU" if ok else "HOUVE FALHA")
sys.exit(0 if ok else 1)
