"""Testes da fase 3 — CAPI Purchase (capi.py).

So testa capi.py e yampi_utils.py, sem Flask, sem banco e sem rede
real: o envio HTTP e mockado com um urlopen falso. Nenhum evento
real e enviado ao Meta nestes testes.

Rodar:  python3 -m unittest discover -s tests -v
        (a partir da raiz do repo)
"""
import hashlib
import io
import json
import os
import sys
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from capi import (
    CapiConfig,
    build_fbc,
    build_purchase_event,
    event_id_for,
    hash_email,
    hash_phone,
    normalize_phone,
    process_purchase,
    send_purchase_event,
    should_send,
)
from yampi_utils import parse_yampi_order

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def load_fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return json.load(f)


VENDA_PAGA = {
    "plataforma": "yampi",
    "order_id": "123456789012",
    "status": "pago",
    "valor": 199.90,
    "moeda": "BRL",
    "cliente_email": "Teste@Exemplo.com ",
    "cliente_telefone": "(41) 99999-9999",
    "fbclid": "FBCLID_TESTE_123",
    "fbp": "fb.1.1700000000000.123456789",
    "ad_id": "",
}

CONFIG_TESTE = CapiConfig(
    access_token="token-teste-capi",
    pixel_id="123456789012345",
)


class FakeResponse:
    """Resposta falsa do urlopen, com context manager."""

    def __init__(self, payload, status=200):
        self._payload = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestHashENormalizacao(unittest.TestCase):
    def test_email_minusculo_sem_espaco_antes_do_hash(self):
        esperado = hashlib.sha256(b"teste@exemplo.com").hexdigest()
        self.assertEqual(hash_email("Teste@Exemplo.com "), esperado)
        self.assertEqual(hash_email(""), "")

    def test_telefone_brasileiro_ganha_55(self):
        self.assertEqual(normalize_phone("(41) 99999-9999"), "5541999999999")
        self.assertEqual(normalize_phone("41 99999-9999"), "5541999999999")
        # Ja vem com 55: nao duplica.
        self.assertEqual(normalize_phone("5541999999999"), "5541999999999")
        self.assertEqual(normalize_phone("+55 (41) 99999-9999"), "5541999999999")

    def test_telefone_com_hash(self):
        esperado = hashlib.sha256(b"5541999999999").hexdigest()
        self.assertEqual(hash_phone("(41) 99999-9999"), esperado)
        self.assertEqual(hash_phone(""), "")

    def test_fbc_montado_a_partir_do_fbclid(self):
        fbc = build_fbc("FBCLID_TESTE_123", 1700000000)
        self.assertEqual(fbc, "fb.1.1700000000000.FBCLID_TESTE_123")

    def test_fbc_ja_pronto_nao_muda(self):
        pronto = "fb.1.1700000000000.123456789"
        self.assertEqual(build_fbc(pronto, 1700000000), pronto)

    def test_fbc_sem_fbclid_vazio(self):
        self.assertEqual(build_fbc("", 1700000000), "")
        self.assertEqual(build_fbc(None, 1700000000), "")

    def test_event_id_deterministico_por_pedido(self):
        self.assertEqual(event_id_for("123"), "purchase-123")
        self.assertEqual(event_id_for("123"), event_id_for("123"))


class TestShouldSend(unittest.TestCase):
    def test_pago_com_fbclid_pode(self):
        pode, motivo = should_send(VENDA_PAGA)
        self.assertTrue(pode)
        self.assertEqual(motivo, "")

    def test_pago_so_com_email_pode(self):
        venda = dict(VENDA_PAGA, fbclid="", cliente_telefone="")
        pode, _ = should_send(venda)
        self.assertTrue(pode)

    def test_pago_so_com_telefone_pode(self):
        venda = dict(VENDA_PAGA, fbclid="", cliente_email="")
        pode, _ = should_send(venda)
        self.assertTrue(pode)

    def test_pago_sem_nenhum_dado_nao_pode(self):
        venda = dict(VENDA_PAGA, fbclid="", cliente_email="", cliente_telefone="")
        pode, motivo = should_send(venda)
        self.assertFalse(pode)
        self.assertIn("sem fbclid", motivo)

    def test_nao_pago_nao_envia(self):
        for status in ("criado", "recusado", "reembolsado", "aguardando_pagamento"):
            pode, _ = should_send(dict(VENDA_PAGA, status=status))
            self.assertFalse(pode, status)

    def test_valor_zero_nao_envia(self):
        pode, motivo = should_send(dict(VENDA_PAGA, valor=0))
        self.assertFalse(pode)
        self.assertIn("valor", motivo)

    def test_sem_order_id_nao_envia(self):
        pode, _ = should_send(dict(VENDA_PAGA, order_id=""))
        self.assertFalse(pode)


class TestBuildPurchaseEvent(unittest.TestCase):
    def test_evento_completo(self):
        evento = build_purchase_event(VENDA_PAGA, event_time=1700000000)
        self.assertEqual(evento["event_name"], "Purchase")
        self.assertEqual(evento["event_time"], 1700000000)
        self.assertEqual(evento["event_id"], "purchase-123456789012")
        self.assertEqual(evento["action_source"], "website")
        self.assertEqual(evento["custom_data"]["currency"], "BRL")
        self.assertAlmostEqual(evento["custom_data"]["value"], 199.90)
        self.assertEqual(evento["custom_data"]["order_id"], "123456789012")
        # fbc e fbp vao crus, sem hash.
        self.assertEqual(
            evento["user_data"]["fbc"], "fb.1.1700000000000.FBCLID_TESTE_123"
        )
        self.assertEqual(evento["user_data"]["fbp"], "fb.1.1700000000000.123456789")
        # Email e telefone vao com hash SHA256.
        self.assertEqual(
            evento["user_data"]["em"],
            [hashlib.sha256(b"teste@exemplo.com").hexdigest()],
        )
        self.assertEqual(
            evento["user_data"]["ph"],
            [hashlib.sha256(b"5541999999999").hexdigest()],
        )

    def test_sem_fbclid_sem_fbc_mas_com_email(self):
        evento = build_purchase_event(
            dict(VENDA_PAGA, fbclid="", fbp=""), event_time=1700000000
        )
        self.assertNotIn("fbc", evento["user_data"])
        self.assertNotIn("fbp", evento["user_data"])
        self.assertIn("em", evento["user_data"])

    def test_ad_id_vira_content_ids(self):
        evento = build_purchase_event(
            dict(VENDA_PAGA, ad_id="120252424329570267"), event_time=1700000000
        )
        self.assertEqual(evento["custom_data"]["content_ids"], ["120252424329570267"])
        self.assertEqual(evento["custom_data"]["content_type"], "product")

    def test_moeda_padrao_brl(self):
        evento = build_purchase_event(dict(VENDA_PAGA, moeda=""), event_time=1700000000)
        self.assertEqual(evento["custom_data"]["currency"], "BRL")


class TestConfig(unittest.TestCase):
    def test_desabilitado_sem_token_ou_pixel(self):
        self.assertFalse(CapiConfig().enabled)
        self.assertFalse(CapiConfig(access_token="x").enabled)
        self.assertFalse(CapiConfig(pixel_id="1").enabled)
        self.assertTrue(CONFIG_TESTE.enabled)

    def test_from_env_le_variaveis(self):
        cfg = CapiConfig.from_env({
            "META_CAPI_ACCESS_TOKEN": "tok",
            "META_PIXEL_ID": "999",
            "META_CAPI_TEST_EVENT_CODE": "TEST123",
        })
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.pixel_id, "999")
        self.assertEqual(cfg.test_event_code, "TEST123")

    def test_from_env_aceita_alias_dataset_id(self):
        cfg = CapiConfig.from_env({
            "META_CAPI_ACCESS_TOKEN": "tok",
            "META_DATASET_ID": "888",
        })
        self.assertEqual(cfg.pixel_id, "888")


class TestSendPurchaseEvent(unittest.TestCase):
    def test_post_para_o_dataset_com_token_e_evento(self):
        chamadas = []

        def urlopen_falso(req, timeout=30):
            chamadas.append(req)
            return FakeResponse({"events_received": 1, "messages": [], "fbtrace_id": "abc"})

        evento = build_purchase_event(VENDA_PAGA, event_time=1700000000)
        ok, resposta = send_purchase_event(evento, CONFIG_TESTE, urlopen=urlopen_falso)
        self.assertTrue(ok)
        self.assertEqual(resposta["events_received"], 1)
        self.assertEqual(len(chamadas), 1)
        req = chamadas[0]
        self.assertEqual(
            req.full_url, "https://graph.facebook.com/v26.0/123456789012345/events"
        )
        self.assertEqual(req.get_header("Authorization"), "Bearer token-teste-capi")
        corpo = json.loads(req.data.decode("utf-8"))
        self.assertEqual(corpo["data"][0]["event_name"], "Purchase")
        self.assertNotIn("test_event_code", corpo)

    def test_test_event_code_vai_no_corpo(self):
        capturado = {}

        def urlopen_falso(req, timeout=30):
            capturado["corpo"] = json.loads(req.data.decode("utf-8"))
            return FakeResponse({"events_received": 1})

        cfg = CapiConfig(
            access_token="token-teste-capi",
            pixel_id="123456789012345",
            test_event_code="TEST12345",
        )
        evento = build_purchase_event(VENDA_PAGA, event_time=1700000000)
        ok, _ = send_purchase_event(evento, cfg, urlopen=urlopen_falso)
        self.assertTrue(ok)
        self.assertEqual(capturado["corpo"]["test_event_code"], "TEST12345")

    def test_erro_http_do_meta_vira_runtime_error(self):
        def urlopen_falso(req, timeout=30):
            corpo = json.dumps({"error": {"message": "Invalid OAuth access token"}}).encode()
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(corpo))

        evento = build_purchase_event(VENDA_PAGA, event_time=1700000000)
        with self.assertRaises(RuntimeError) as ctx:
            send_purchase_event(evento, CONFIG_TESTE, urlopen=urlopen_falso)
        self.assertIn("Invalid OAuth", str(ctx.exception))

    def test_events_received_zero_nao_e_ok(self):
        ok, _ = send_purchase_event(
            build_purchase_event(VENDA_PAGA, event_time=1700000000),
            CONFIG_TESTE,
            urlopen=lambda req, timeout=30: FakeResponse({"events_received": 0}),
        )
        self.assertFalse(ok)

    def test_sem_config_levanta_value_error(self):
        with self.assertRaises(ValueError):
            send_purchase_event(
                build_purchase_event(VENDA_PAGA, event_time=1700000000),
                CapiConfig(),
                urlopen=lambda req, timeout=30: FakeResponse({"events_received": 1}),
            )


class TestParseYampiParaCapi(unittest.TestCase):
    def test_fixture_pago_traz_telefone_e_fbclid(self):
        pedido = parse_yampi_order(load_fixture("yampi_order_paid.json"))
        self.assertEqual(pedido["cliente_telefone"], "5541999999999")
        self.assertEqual(pedido["cliente_email"], "teste@exemplo.com")
        self.assertEqual(pedido["fbclid"], "FBCLID_TESTE_123")
        # Telefone e email bastam para o CAPI mesmo sem fbclid.
        pode, _ = should_send(dict(pedido, plataforma="yampi"))
        self.assertTrue(pode)

    def test_fbp_vem_de_metadata_quando_existir(self):
        pedido = parse_yampi_order({
            "event": "order.paid",
            "resource": {
                "number": "999",
                "value_total": 50.0,
                "metadata": {"data": [
                    {"key": "fbp", "value": "fb.1.1700000000000.999"},
                    {"key": "fbclid", "value": "CLID999"},
                ]},
                "customer": {"data": {"email": "a@b.com"}},
                "status": {"data": {"alias": "paid"}},
            },
        })
        self.assertEqual(pedido["fbp"], "fb.1.1700000000000.999")
        self.assertEqual(pedido["fbclid"], "CLID999")


class FakeCursor:
    """Cursor falso minimo para process_purchase (sem banco)."""

    def __init__(self, store):
        self.store = store

    def execute(self, sql, params=None):
        self._last_sql = sql
        self._last_params = params

    def fetchone(self):
        # ja_enviado: SELECT 1 ... -> None quando nao enviado.
        if "SELECT 1 FROM capi_events" in getattr(self, "_last_sql", ""):
            key = (self._last_params[0], self._last_params[1])
            return (1,) if key in self.store else None
        return None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeConn:
    """Conexao falsa minima para process_purchase (sem banco)."""

    def __init__(self):
        self.store = set()
        self.commits = 0

    def cursor(self):
        return FakeCursor(self.store)

    def commit(self):
        self.commits += 1


class TestProcessPurchaseSemBanco(unittest.TestCase):
    def test_desabilitado_sem_config_registra_e_nao_chama_sender(self):
        chamadas = []
        conn = FakeConn()
        resultado = process_purchase(
            conn, VENDA_PAGA, config=CapiConfig(),
            sender=lambda e, c: chamadas.append(e) or (True, {"events_received": 1}),
        )
        self.assertEqual(resultado["status"], "desabilitado")
        self.assertEqual(chamadas, [])

    def test_pulado_sem_dados_registra_e_nao_chama_sender(self):
        chamadas = []
        conn = FakeConn()
        venda = dict(VENDA_PAGA, fbclid="", cliente_email="", cliente_telefone="")
        resultado = process_purchase(
            conn, venda, config=CONFIG_TESTE,
            sender=lambda e, c: chamadas.append(e) or (True, {"events_received": 1}),
        )
        self.assertEqual(resultado["status"], "pulado")
        self.assertEqual(chamadas, [])

    def test_erro_do_sender_vira_status_erro_sem_levantar(self):
        conn = FakeConn()

        def sender_falho(evento, config):
            raise RuntimeError("Meta CAPI HTTP 400: token invalido")

        resultado = process_purchase(conn, VENDA_PAGA, config=CONFIG_TESTE, sender=sender_falho)
        self.assertEqual(resultado["status"], "erro")
        self.assertIn("token invalido", resultado["motivo"])

    def test_enviado_quando_sender_confirma(self):
        conn = FakeConn()
        resultado = process_purchase(
            conn, VENDA_PAGA, config=CONFIG_TESTE,
            sender=lambda e, c: (True, {"events_received": 1, "messages": []}),
        )
        self.assertEqual(resultado["status"], "enviado")
        self.assertEqual(resultado["events_received"], 1)
        self.assertEqual(resultado["event_id"], "purchase-123456789012")


if __name__ == "__main__":
    unittest.main()
