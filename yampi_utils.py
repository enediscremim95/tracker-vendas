"""Funcoes puras do webhook da Yampi (Sublimando).

Sem Flask e sem banco: da para testar sem subir o app e sem Neon.
O main.py importa daqui. Nada aqui executa nada na importacao.

Fontes do formato do payload:
- Documentacao oficial Yampi, "Visao Geral" de webhooks:
  https://docs.yampi.com.br/api-reference/introduction-webhook
  Topo: {"event", "time", "merchant": {"id", "alias"},
         "resource": {...}}
  Eventos oficiais: order.created, order.updated, order.paid,
  order.status.updated.
- Central de ajuda Yampi, "Como usar Metadata e UTMs na Yampi?":
  https://help.yampi.com.br/pt-BR/articles/12166025-como-usar-metadata-e-utms-na-yampi
  UTMs vao na URL da loja e chegam em resource.utm_*.
  Metadata so vale na URL de checkout e chega em
  resource.metadata.data como lista [{key, value}].
  So utm_source e utm_campaign aparecem no painel; utm_medium,
  utm_content e utm_term tambem sao capturados, mas nao aparecem.
- Trackzeira, "Webhook da Yampi":
  https://trackzeira.com/docs/webhooks/yampi
  Eventos para marcar: order.created, order.paid,
  order.status.updated.
- Whapi, "Yampi WhatsApp Integration":
  https://whapi.cloud/blog/yampi-whatsapp-integration
  Seis eventos: order.created, order.paid, order.status.updated,
  transaction.payment.refused, cart.reminder, order.cancellation.
  Assinatura HMAC-SHA256 no header x-yampi-hmac-sha256, do corpo
  bruto, codificada em base64.

NAO CONFIRMADO na documentacao oficial e precisa de validacao
com um pedido real da Sublimando:
- fbclid / fbc / fbp no payload. Nao aparecem no exemplo oficial.
  O codigo procura esses valores em metadata (metadata[fbclid],
  metadata[fbc], metadata[fbp]) e em campos diretos do resource,
  mas um pedido real pode nao trazer nenhum deles.
- Reembolso e chargeback como evento proprio. A lista oficial so
  tem order.created, order.updated, order.paid e
  order.status.updated. Reembolso/chargeback, se existirem, devem
  chegar como order.status.updated com status.alias = refunded /
  chargeback, ou como desire_status. O mapeamento abaixo aceita
  esses aliases, mas isso ainda nao foi visto num payload real.
- O formato exato da assinatura (base64 ou hexadecimal). O exemplo
  da Whapi usa base64; o codigo aceita os dois.
- Se value_total vem sempre em reais (199.90) e nunca em centavos.
  O exemplo oficial mostra 199.90, entao NAO se divide por 100,
  diferente de Kiwify/TheMembers, que mandam centavos.
"""

import base64
import hashlib
import hmac
from datetime import datetime

UTM_FIELDS = ["utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term"]

# Status financeiros: esses podem sobrescrever o status gravado.
# Status de entrega (enviado, entregue...) nao sobrescrevem um "pago",
# senao a venda some do dashboard de vendas pagas.
_FINANCIAL_ALIAS = {
    "waiting_payment": "aguardando_pagamento",
    "pending": "aguardando_pagamento",
    "paid": "pago",
    "approved": "pago",
    "refused": "recusado",
    "cancelled": "cancelado",
    "canceled": "cancelado",
    "refunded": "reembolsado",      # NAO CONFIRMADO, ver docstring
    "chargeback": "chargeback",     # NAO CONFIRMADO, ver docstring
    "charged_back": "chargeback",   # NAO CONFIRMED, ver docstring
    "expired": "expirado",
}

_NON_FINANCIAL_ALIAS = {
    "shipped": "enviado",
    "in_transit": "em_transito",
    "delivered": "entregue",
    "processing": "em_processamento",
}


def unwrap_data(obj):
    """Desembrulha o padrao Yampi {"data": {...}} ou {"data": [...]}.

    Se nao houver "data", devolve o proprio objeto.
    """
    if isinstance(obj, dict) and "data" in obj:
        return obj["data"]
    return obj


def metadata_to_dict(metadata):
    """Normaliza metadata da Yampi para dict {chave: valor em texto}.

    Formatos aceitos (todos vistos na documentacao):
    - {"data": [{"key": "utm_source", "value": "facebook"}, ...]}
    - [{"key": ..., "value": ...}]
    - {"utm_source": "facebook", ...}
    - None / qualquer outra coisa -> {}
    """
    result = {}
    if metadata is None:
        return result
    metadata = unwrap_data(metadata)
    if isinstance(metadata, dict):
        for key, value in metadata.items():
            if value is None:
                continue
            result[str(key)] = str(value)
    elif isinstance(metadata, list):
        for item in metadata:
            if isinstance(item, dict) and "key" in item:
                value = item.get("value")
                if value is not None:
                    result[str(item["key"])] = str(value)
    return result


def _is_numeric_id(value):
    """True quando o valor e um ID de anuncio (so digitos)."""
    text = str(value or "").strip()
    return bool(text) and text.isdigit()


def extract_utms_yampi(resource):
    """Extrai UTMs (e fbclid/ad_id, se existirem) de um resource Yampi.

    Prioridade:
    1. Campos diretos resource.utm_* (documentacao oficial).
    2. Chaves utm_* dentro de metadata (lista ou dict).
    3. fbclid/fbc/fbp/ad_id so de metadata ou de campo direto,
       quando existirem. NAO CONFIRMADO no payload oficial.
    4. ad_id, quando nao vier direto: utm_term numerico primeiro
       (padrao novo da Sublimando, 16/12/2026: utm_term={{ad.id}}),
       e so como fallback utm_content numerico (anuncios antigos
       com utm_content={{ad.id}}). utm_content com o nome do
       anuncio NAO vira ad_id: a pagina da Sublimando precisa do
       nome ali para as frases do WhatsApp/CRM/pixel.
    """
    resource = resource or {}
    meta = metadata_to_dict(resource.get("metadata"))
    utms = {}
    for field in UTM_FIELDS:
        value = resource.get(field) or meta.get(field) or meta.get(field.upper()) or ""
        utms[field] = str(value) if value is not None else ""
    fbclid = (
        resource.get("fbclid")
        or meta.get("fbclid")
        or meta.get("fbc")
        or ""
    )
    # fbp: id do navegador (cookie _fbp). Tambem nao confirmado no
    # payload oficial; procura em metadata e em campo direto.
    fbp = resource.get("fbp") or meta.get("fbp") or meta.get("_fbp") or ""
    ad_id = resource.get("ad_id") or meta.get("ad_id") or ""
    ad_id = str(ad_id).strip() if ad_id is not None else ""
    if not ad_id and _is_numeric_id(utms["utm_term"]):
        ad_id = utms["utm_term"].strip()
    if not ad_id and _is_numeric_id(utms["utm_content"]):
        ad_id = utms["utm_content"].strip()
    return {
        **utms,
        "fbclid": str(fbclid) if fbclid is not None else "",
        "fbp": str(fbp) if fbp is not None else "",
        "ad_id": str(ad_id) if ad_id is not None else "",
        "metadata": meta,
    }


def parse_yampi_datetime(value):
    """Converte data da Yampi para datetime ou None.

    Formatos aceitos:
    - {"date": "2025-01-01 12:00:00.000000", "timezone": ...}
    - "2025-01-01 12:00:00.000000" / "2025-01-01 12:00:00"
    - "2025-01-01T12:00:00Z" / com offset
    """
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("date") or value.get("datetime") or None
        if value is None:
            return None
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f%z",
                "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _status_from_alias(alias):
    """Mapeia status.alias da Yampi.

    Retorna (status_pt, e_financeiro).
    Alias desconhecido volta como o proprio alias, nao financeiro.
    """
    alias = (alias or "").strip().lower()
    if alias in _FINANCIAL_ALIAS:
        return _FINANCIAL_ALIAS[alias], True
    if alias in _NON_FINANCIAL_ALIAS:
        return _NON_FINANCIAL_ALIAS[alias], False
    if alias:
        return alias, False
    return "", False


def map_yampi_status(event, resource):
    """Mapeia (evento, resource) para (status, e_financeiro).

    e_financeiro = True quer dizer que esse status pode sobrescrever
    o status ja gravado do pedido. False quer dizer que o webhook so
    atualiza o payload_raw, sem mudar o status (ex.: pedido enviado
    depois de pago nao pode deixar de ser "pago").
    """
    event = (event or "").strip()
    resource = resource or {}
    status_obj = unwrap_data(resource.get("status") or {})
    alias = status_obj.get("alias") if isinstance(status_obj, dict) else ""
    alias_status, alias_financial = _status_from_alias(alias)

    if event == "order.paid":
        return "pago", True
    if event == "order.created":
        return "criado", True
    if event == "transaction.payment.refused":
        return "recusado", True
    if event == "order.cancellation":
        return "cancelado", True
    if event in ("order.updated", "order.status.updated"):
        # So muda o status se o alias for financeiro. Sem alias
        # financeiro, mantem o status que ja estava gravado.
        if alias_financial:
            return alias_status, True
        if alias_status:
            return alias_status, False
        return "atualizado", False
    # Evento nao mapeado: nao inventa status, devolve o evento.
    return event or "atualizado", False


def verify_yampi_signature(raw_body, signature, secret):
    """Confere a assinatura HMAC-SHA256 da Yampi.

    raw_body: bytes exatos recebidos (nao o JSON re-serializado).
    signature: valor do header x-yampi-hmac-sha256.
    secret: YAMPI_WEBHOOK_SECRET (variavel de ambiente).
    Aceita base64 (exemplo da Whapi) e hexadecimal.
    Sem segredo configurado, retorna False e quem chama decide
    (o main.py registra aviso e segue, igual ao modo debug que
    ja existe no webhook da TheMembers).
    """
    if not secret or not signature:
        return False
    if isinstance(raw_body, str):
        raw_body = raw_body.encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).digest()
    expected_b64 = base64.b64encode(digest).decode()
    expected_hex = digest.hex()
    signature = signature.strip()
    return (
        hmac.compare_digest(signature, expected_b64)
        or hmac.compare_digest(signature, expected_hex)
    )


def parse_yampi_order(body):
    """Extrai um pedido Yampi para gravar em vendas.

    body: JSON completo do webhook.
    Retorna dict com order_id, produto, valor (reais, sem /100),
    status, status_e_financeiro, cliente_nome, cliente_email,
    cliente_telefone, utms, fbclid, fbp, ad_id, order_created_at,
    event.
    Levanta ValueError se nao houver order_id, ou se for
    cart.reminder (que nao e pedido; quem chama deve ignorar
    sem gravar nada e responder 200).
    """
    if not isinstance(body, dict):
        raise ValueError("payload da Yampi nao e um objeto JSON")
    event = (body.get("event") or "").strip()
    if event == "cart.reminder":
        raise ValueError("cart.reminder nao e pedido; ignorar sem gravar")
    resource = body.get("resource") or {}
    if not isinstance(resource, dict):
        raise ValueError("payload da Yampi sem resource")

    order_id = resource.get("number") or resource.get("id") or ""
    order_id = str(order_id).strip()
    if not order_id:
        raise ValueError("payload da Yampi sem resource.number nem resource.id")

    # Produto: primeiro item; se houver varios, junta os titulos.
    produtos = []
    items = unwrap_data(resource.get("items") or [])
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            sku = unwrap_data(item.get("sku") or {})
            titulo = (
                (sku.get("title") if isinstance(sku, dict) else None)
                or item.get("title")
                or item.get("name")
                or (sku.get("sku") if isinstance(sku, dict) else None)
                or item.get("item_sku")
                or ""
            )
            if titulo:
                produtos.append(str(titulo))
    produto = ", ".join(produtos)

    # Valor em reais, conforme exemplo oficial (199.90).
    # NAO dividir por 100 (diferente de Kiwify/TheMembers).
    valor = None
    for fonte in (resource.get("value_total"), resource.get("buyer_value_total")):
        if fonte is not None:
            valor = fonte
            break
    if valor is None:
        transactions = unwrap_data(resource.get("transactions") or [])
        if isinstance(transactions, list) and transactions:
            first = transactions[0]
            if isinstance(first, dict):
                valor = first.get("amount")
    try:
        valor = float(valor) if valor is not None else 0.0
    except (TypeError, ValueError):
        valor = 0.0

    cliente = unwrap_data(resource.get("customer") or {})
    if not isinstance(cliente, dict):
        cliente = {}
    cliente_nome = (
        cliente.get("name")
        or " ".join(
            part for part in (cliente.get("first_name"), cliente.get("last_name")) if part
        )
        or ""
    )
    cliente_email = cliente.get("email") or ""
    # Telefone: a Yampi manda phone como objeto {full_number,
    # formated_number, number, area_code}. O CAPI usa o telefone
    # (com hash SHA256) como dado de correspondencia, por isso o
    # parse devolve o numero completo quando existir.
    telefone_obj = cliente.get("phone") or {}
    if isinstance(telefone_obj, dict):
        cliente_telefone = (
            telefone_obj.get("full_number")
            or telefone_obj.get("formated_number")
            or telefone_obj.get("number")
            or ""
        )
    elif isinstance(telefone_obj, str):
        cliente_telefone = telefone_obj
    else:
        cliente_telefone = ""
    cliente_telefone = str(cliente_telefone or "")

    utms = extract_utms_yampi(resource)
    status, status_e_financeiro = map_yampi_status(event, resource)

    return {
        "event": event,
        "order_id": order_id,
        "resource_id": str(resource.get("id") or ""),
        "produto": produto,
        "valor": valor,
        "moeda": "BRL",
        "status": status,
        "status_e_financeiro": status_e_financeiro,
        "cliente_nome": cliente_nome,
        "cliente_email": cliente_email,
        "cliente_telefone": cliente_telefone,
        "utm_source": utms["utm_source"],
        "utm_medium": utms["utm_medium"],
        "utm_campaign": utms["utm_campaign"],
        "utm_content": utms["utm_content"],
        "utm_term": utms["utm_term"],
        "fbclid": utms["fbclid"],
        "fbp": utms["fbp"],
        "ad_id": utms["ad_id"],
        "order_created_at": parse_yampi_datetime(resource.get("created_at")),
    }
