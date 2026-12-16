"""Fase 2 — logica pura de sincronizacao de gasto (Meta e Google).

Sem Flask, sem banco e sem chamadas de rede: so parse e calculo,
para dar para testar sem subir o app e sem token.
Ver docs/fase2-meta-google.md.
"""

# Acoes do Meta que contam como compra. Ordem importa: omni_purchase
# ja agrega as compras do pixel + app; os outros so entram se ele
# nao vier, para nao contar a mesma venda duas vezes.
META_PURCHASE_ACTIONS = (
    "omni_purchase",
    "offsite_conversion.fb_pixel_purchase",
    "onsite_conversion.purchase",
    "purchase",
)

GOOGLE_AD_ID_FIELDS = ("ad_group_ad.ad.id",)


def _to_float(value, default=0.0):
    try:
        if value is None:
            return default
        if isinstance(value, dict):
            value = value.get("value", default)
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value, default=0):
    try:
        if value is None:
            return default
        if isinstance(value, dict):
            value = value.get("value", default)
        return int(float(value))
    except (TypeError, ValueError):
        return default


def parse_meta_actions(actions):
    """Extrai a contagem de compras da lista `actions` do Insights.

    actions e uma lista de {"action_type": ..., "value": ...}, onde
    value e a QUANTIDADE de acoes, nao a receita. A receita vem de
    `action_values` (ver parse_meta_action_values). Retorna 0
    quando nao ha compra. Nao soma tipos diferentes, para nao
    contar a mesma venda duas vezes.
    """
    if not isinstance(actions, list):
        return 0
    by_type = {}
    for item in actions:
        if isinstance(item, dict) and item.get("action_type"):
            by_type[item["action_type"]] = _to_int(item.get("value"))
    for action_type in META_PURCHASE_ACTIONS:
        if action_type in by_type:
            return by_type[action_type]
    return 0


def parse_meta_action_values(action_values):
    """Receita por tipo de acao, quando o Meta devolve action_values."""
    if not isinstance(action_values, list):
        return 0.0
    for item in action_values:
        if isinstance(item, dict) and item.get("action_type") in META_PURCHASE_ACTIONS:
            return _to_float(item.get("value"))
    return 0.0


def parse_meta_insights_row(row, ad_account_id, ad_account_name, currency):
    """Normaliza uma linha diaria de /insights level=ad do Meta.

    Entrada: dict com date_start, campaign_id, campaign_name,
    adset_id, adset_name, id, name, spend, impressions, clicks,
    actions, action_values. spend pode vir como string, numero
    ou {"value": ..., "unit": ...} (formato do meta-ads-cli).
    Saida: dict pronto para upsert em ads_spend (plataforma='meta').
    Retorna None quando nao ha data ou ad_id.
    """
    if not isinstance(row, dict):
        return None
    date = row.get("date_start") or row.get("date_stop")
    ad_id = str(row.get("id") or row.get("ad_id") or "")
    if not date or not ad_id:
        return None
    vendas = parse_meta_actions(row.get("actions"))
    receita = parse_meta_action_values(row.get("action_values"))
    # omni_purchase as vezes vem como campo direto no Insights.
    if vendas == 0 and row.get("omni_purchase") is not None:
        vendas = _to_int(row.get("omni_purchase"))
        receita = _to_float(row.get("omni_purchase_values"), receita)
    return {
        "plataforma": "meta",
        "data": str(date)[:10],
        "ad_account_id": str(ad_account_id),
        "ad_account_name": ad_account_name or "",
        "campaign_id": str(row.get("campaign_id") or ""),
        "campaign_name": row.get("campaign_name") or "",
        "adset_id": str(row.get("adset_id") or ""),
        "adset_name": row.get("adset_name") or "",
        "ad_id": ad_id,
        "ad_name": row.get("name") or row.get("ad_name") or "",
        "gasto": _to_float(row.get("spend") or row.get("amount_spent")),
        "impressoes": _to_int(row.get("impressions")),
        "cliques": _to_int(row.get("clicks")),
        "vendas_meta": vendas,
        "receita_meta": receita,
        "conversoes": vendas,
        "valor_conversoes": receita,
        "moeda": currency or "BRL",
    }


def parse_google_gaql_row(row):
    """Normaliza uma linha GAQL de ad_group_ad do Google Ads.

    Entrada: dict no formato da API REST searchStream, com
    campaign, adGroup, adGroupAd e metrics (costMicros,
    impressions, clicks, conversions, conversionsValue).
    Saida: dict pronto para upsert em ads_spend (plataforma='google').
    Retorna None quando nao ha data ou ad_id.
    """
    if not isinstance(row, dict):
        return None
    metrics = row.get("metrics") or {}
    segments = row.get("segments") or {}
    date = segments.get("date")
    ad = (row.get("adGroupAd") or {}).get("ad") or {}
    ad_id = str(ad.get("id") or "")
    if not date or not ad_id:
        return None
    campaign = row.get("campaign") or {}
    ad_group = row.get("adGroup") or {}
    customer = row.get("customer") or {}
    cost_micros = _to_float(metrics.get("costMicros"))
    return {
        "plataforma": "google",
        "data": str(date)[:10],
        "ad_account_id": str(customer.get("id") or row.get("customer_id") or ""),
        "ad_account_name": customer.get("descriptiveName") or "",
        "campaign_id": str(campaign.get("id") or ""),
        "campaign_name": campaign.get("name") or "",
        "adset_id": str(ad_group.get("id") or ""),
        "adset_name": ad_group.get("name") or "",
        "ad_id": ad_id,
        "ad_name": ad.get("name") or "",
        "gasto": cost_micros / 1_000_000,
        "impressoes": _to_int(metrics.get("impressions")),
        "cliques": _to_int(metrics.get("clicks")),
        "vendas_meta": _to_int(metrics.get("conversions")),
        "receita_meta": _to_float(metrics.get("conversionsValue")),
        "conversoes": _to_int(metrics.get("conversions")),
        "valor_conversoes": _to_float(metrics.get("conversionsValue")),
        "moeda": row.get("currency") or metrics.get("currencyCode") or "BRL",
    }


def roas(receita_paga, gasto):
    """ROAS real = receita do checkout / gasto. None quando sem gasto."""
    gasto = _to_float(gasto)
    if gasto <= 0:
        return None
    return _to_float(receita_paga) / gasto


def cpa(gasto, vendas_pagas):
    """CPA real = gasto / vendas pagas no checkout. None quando sem venda."""
    vendas_pagas = _to_int(vendas_pagas)
    if vendas_pagas <= 0:
        return None
    return _to_float(gasto) / vendas_pagas


def divergencia(vendas_meta, vendas_pagas):
    """Vendas do gerenciador menos vendas do checkout. Pode ser negativa."""
    return _to_int(vendas_meta) - _to_int(vendas_pagas)


def _is_ad_id(value):
    """True quando o valor e um ID de anuncio (so digitos).

    IDs de anuncio do Meta e do Google sao numericos. Um utm_content
    com o nome do anuncio ("kit-padrinho-video-01") nao e ID, e um
    utm_term com publico/palavra-chave tambem nao.
    """
    text = str(value or "").strip()
    return bool(text) and text.isdigit()


def join_key_venda(venda):
    """Chaves de ligacao de uma venda (tabela vendas) com ads_spend.

    Padrao de UTM da Sublimando (definido em 16/12/2026, definitivo):
    utm_content={{ad.name}} (nome do anuncio, NUNCA o ID) e
    utm_term={{ad.id}} (ID do anuncio). A pagina da Sublimando le o
    nome do anuncio no utm_content para montar as frases do botao do
    WhatsApp, da origem do lead no CRM e do pixel; se chegar numero
    no utm_content, tudo cai na mensagem geral.

    Ordem: (1) ad_id exato, (2) utm_term numerico (= ad_id no padrao
    novo), (3) utm_content numerico (fallback para anuncios antigos
    que ainda usam utm_content={{ad.id}}), (4) utm_campaign = nome
    da campanha. Retorna lista de (tipo, valor).
    """
    keys = []
    if venda.get("ad_id"):
        keys.append(("ad_id", str(venda["ad_id"])))
    if _is_ad_id(venda.get("utm_term")):
        keys.append(("utm_term", str(venda["utm_term"]).strip()))
    if _is_ad_id(venda.get("utm_content")):
        keys.append(("utm_content", str(venda["utm_content"]).strip()))
    if venda.get("utm_campaign"):
        keys.append(("utm_campaign", str(venda["utm_campaign"])))
    return keys
