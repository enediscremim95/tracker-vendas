#!/usr/bin/env python3
"""Fase 2 — sincronizacao de gasto do Google Ads para ads_spend.

Somente leitura (GoogleAdsService.SearchStream, GAQL). Nao cria,
pausa, edita ou exclui nada no Google Ads.

Autenticacao (pos-sunset do developer token, 09/09/2026):
  - Google Cloud project com Google Ads API ativada, nivel Explorer
    (2.880 operacoes/dia em producao) ou Basic (15.000/dia).
  - OAuth 2.0 Desktop, escopo https://www.googleapis.com/auth/adwords,
    refresh token gerado uma vez.
  - Developer token NAO e mais necessario; se enviado, e ignorado.
  - Ver docs/fase2-meta-google.md, secao Google.

Uso:
  GADS_CLIENT_ID=... GADS_CLIENT_SECRET=... GADS_REFRESH_TOKEN=... \
  GADS_CUSTOMER_IDS=1234567890,2345678901 DATABASE_URL=... \
  python3 sync_google.py --days 7

Variaveis:
  GADS_CLIENT_ID, GADS_CLIENT_SECRET, GADS_REFRESH_TOKEN  obrigatorios
  GADS_CUSTOMER_IDS   obrigatorio, IDs de 10 digitos sem hifen, separados por virgula
  GADS_LOGIN_CUSTOMER_ID  opcional, MCC (10 digitos sem hifen), quando as
                          contas sao acessadas via MCC
  GADS_CURRENCY       opcional, padrao BRL (moeda de cada conta nao vem
                      na GAQL de ad_group_ad; conferir no dashboard)
  DATABASE_URL        obrigatorio, Postgres do tracker (Neon)
  DRY_RUN=1           nao grava no banco, so mostra o que gravaria
"""
import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, timedelta

import psycopg2
from psycopg2.extras import RealDictCursor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ads_common import parse_google_gaql_row
from sync_meta import UPSERT_SQL

GAQL = """
SELECT
  campaign.id, campaign.name,
  ad_group.id, ad_group.name,
  ad_group_ad.ad.id, ad_group_ad.ad.name,
  customer.id, customer.descriptive_name,
  metrics.cost_micros, metrics.impressions, metrics.clicks,
  metrics.conversions, metrics.conversions_value,
  segments.date
FROM ad_group_ad
WHERE segments.date BETWEEN '{since}' AND '{until}'
  AND metrics.impressions > 0
"""


def refresh_access_token(client_id, client_secret, refresh_token):
    body = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token", data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))["access_token"]


def search_stream(access_token, customer_id, login_customer_id, query):
    url = f"https://googleads.googleapis.com/v20/customers/{customer_id}/googleAds:searchStream"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }
    if login_customer_id:
        headers["login-customer-id"] = login_customer_id
    body = json.dumps({"query": query}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    rows = []
    for batch in payload:
        for result in batch.get("results", []):
            rows.append(result)
    return rows


def main():
    parser = argparse.ArgumentParser(description="Sync Google Ads -> ads_spend (somente leitura)")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--since", default="")
    parser.add_argument("--until", default="")
    args = parser.parse_args()

    client_id = os.environ.get("GADS_CLIENT_ID", "")
    client_secret = os.environ.get("GADS_CLIENT_SECRET", "")
    refresh_token = os.environ.get("GADS_REFRESH_TOKEN", "")
    customer_ids = [c.strip() for c in os.environ.get("GADS_CUSTOMER_IDS", "").split(",") if c.strip()]
    database_url = os.environ.get("DATABASE_URL", "")
    if not (client_id and client_secret and refresh_token):
        print("ERRO: GADS_CLIENT_ID, GADS_CLIENT_SECRET e GADS_REFRESH_TOKEN sao obrigatorios", file=sys.stderr)
        return 2
    if not customer_ids:
        print("ERRO: GADS_CUSTOMER_IDS nao configurado (IDs de 10 digitos, sem hifen)", file=sys.stderr)
        return 2
    if not database_url and os.environ.get("DRY_RUN") != "1":
        print("ERRO: DATABASE_URL nao configurado", file=sys.stderr)
        return 2

    until = args.until or date.today().isoformat()
    since = args.since or (date.fromisoformat(until) - timedelta(days=args.days - 1)).isoformat()
    login_customer_id = os.environ.get("GADS_LOGIN_CUSTOMER_ID", "")
    currency = os.environ.get("GADS_CURRENCY", "BRL")
    dry_run = os.environ.get("DRY_RUN") == "1"
    query = GAQL.format(since=since, until=until)

    access_token = refresh_access_token(client_id, client_secret, refresh_token)
    total_rows = 0
    total_gasto = 0.0
    conn = None if dry_run else psycopg2.connect(database_url, cursor_factory=RealDictCursor)
    try:
        for customer_id in customer_ids:
            raw_rows = search_stream(access_token, customer_id, login_customer_id, query)
            parsed = []
            for row in raw_rows:
                row = dict(row)
                row["customer_id"] = customer_id
                row["currency"] = currency
                item = parse_google_gaql_row(row)
                if item:
                    parsed.append(item)
            print(f"{customer_id}: {len(raw_rows)} linhas brutas, {len(parsed)} normalizadas, {since}..{until}")
            for item in parsed:
                total_rows += 1
                total_gasto += item["gasto"]
                if not dry_run:
                    with conn.cursor() as cur:
                        cur.execute(UPSERT_SQL, item)
            if not dry_run:
                conn.commit()
    finally:
        if conn:
            conn.close()
    print(f"OK: {total_rows} linhas dia/anuncio, gasto total {total_gasto:.2f} {currency}, dry_run={dry_run}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
