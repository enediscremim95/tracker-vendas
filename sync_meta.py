#!/usr/bin/env python3
"""Fase 2 — sincronizacao de gasto do Meta Ads para ads_spend.

Somente leitura. Nao cria, pausa, edita ou exclui nada no Meta.
Usa a Meta Marketing API direto (Graph API /insights), com um
System User Token de longa duracao, escopos ads_read + read_insights.

Por que nao usa o meta-ads-cli do Muse: o token do Muse e gerenciado
pelo Hatch e nao pode ser exportado para o Railway. O sync precisa
do proprio token, criado no Business Manager. Ver docs/fase2-meta-google.md.

Uso:
  META_ACCESS_TOKEN=... DATABASE_URL=... python3 sync_meta.py --days 7
  META_ACCESS_TOKEN=... DATABASE_URL=... python3 sync_meta.py --days 30 --accounts 825857545712992,1374787310199290,3959117031022226

Variaveis:
  META_ACCESS_TOKEN  obrigatorio, System User Token (nunca no codigo)
  META_API_VERSION   opcional, padrao v26.0
  META_AD_ACCOUNTS   opcional, lista "id:nome:moeda,id:nome:moeda".
                     Padrao: as 3 contas da Sublimando.
  DATABASE_URL       obrigatorio, Postgres do tracker (Neon)
  DRY_RUN=1          nao grava no banco, so mostra o que gravaria
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta

import psycopg2
from psycopg2.extras import RealDictCursor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ads_common import parse_meta_insights_row

DEFAULT_ACCOUNTS = [
    ("825857545712992", "CA 01 - SUBLIMANDO - PARANÁ", "BRL"),
    ("1374787310199290", "CA 03 - SUBLIMANDO", "BRL"),
    ("3959117031022226", "CA 02 - SUBLIMANDO - SANTA CATARINA", "BRL"),
]

FIELDS = (
    "campaign_id,campaign_name,adset_id,adset_name,ad_id,ad_name,"
    "spend,impressions,clicks,actions,action_values"
)


def parse_accounts(raw):
    accounts = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        bits = part.split(":")
        accounts.append((bits[0], bits[1] if len(bits) > 1 else "", bits[2] if len(bits) > 2 else "BRL"))
    return accounts or DEFAULT_ACCOUNTS


def fetch_insights(token, version, account_id, since, until):
    """GET /act_<id>/insights level=ad time_increment=1, com paginacao."""
    rows = []
    url = f"https://graph.facebook.com/{version}/act_{account_id}/insights"
    params = {
        "level": "ad",
        "time_increment": "1",
        "time_range": json.dumps({"since": since, "until": until}),
        "fields": FIELDS,
        "limit": "500",
        "access_token": token,
    }
    next_url = url + "?" + urllib.parse.urlencode(params)
    while next_url:
        req = urllib.request.Request(next_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        rows.extend(payload.get("data") or [])
        paging = payload.get("paging") or {}
        next_url = paging.get("next")
        time.sleep(0.2)  # respeita rate limit do Meta
    return rows


UPSERT_SQL = """
INSERT INTO ads_spend
  (plataforma, data, ad_account_id, ad_account_name, campaign_id, campaign_name,
   adset_id, adset_name, ad_id, ad_name, gasto, impressoes, cliques,
   vendas_meta, receita_meta, conversoes, valor_conversoes, moeda, atualizado_em)
VALUES
  (%(plataforma)s, %(data)s, %(ad_account_id)s, %(ad_account_name)s, %(campaign_id)s, %(campaign_name)s,
   %(adset_id)s, %(adset_name)s, %(ad_id)s, %(ad_name)s, %(gasto)s, %(impressoes)s, %(cliques)s,
   %(vendas_meta)s, %(receita_meta)s, %(conversoes)s, %(valor_conversoes)s, %(moeda)s, NOW())
ON CONFLICT (plataforma, data, ad_account_id, ad_id) DO UPDATE SET
  ad_account_name = EXCLUDED.ad_account_name,
  campaign_id = EXCLUDED.campaign_id, campaign_name = EXCLUDED.campaign_name,
  adset_id = EXCLUDED.adset_id, adset_name = EXCLUDED.adset_name,
  ad_name = EXCLUDED.ad_name, gasto = EXCLUDED.gasto,
  impressoes = EXCLUDED.impressoes, cliques = EXCLUDED.cliques,
  vendas_meta = EXCLUDED.vendas_meta, receita_meta = EXCLUDED.receita_meta,
  conversoes = EXCLUDED.conversoes, valor_conversoes = EXCLUDED.valor_conversoes,
  moeda = EXCLUDED.moeda, atualizado_em = NOW()
"""


def main():
    parser = argparse.ArgumentParser(description="Sync Meta Ads -> ads_spend (somente leitura)")
    parser.add_argument("--days", type=int, default=7, help="quantos dias para tras, padrao 7")
    parser.add_argument("--accounts", default="", help="lista id:nome:moeda separada por virgula")
    parser.add_argument("--since", default="", help="data inicial YYYY-MM-DD (sobrescreve --days)")
    parser.add_argument("--until", default="", help="data final YYYY-MM-DD")
    args = parser.parse_args()

    token = os.environ.get("META_ACCESS_TOKEN", "")
    database_url = os.environ.get("DATABASE_URL", "")
    if not token:
        print("ERRO: META_ACCESS_TOKEN nao configurado", file=sys.stderr)
        return 2
    if not database_url and os.environ.get("DRY_RUN") != "1":
        print("ERRO: DATABASE_URL nao configurado", file=sys.stderr)
        return 2

    version = os.environ.get("META_API_VERSION", "v26.0")
    until = args.until or date.today().isoformat()
    since = args.since or (date.fromisoformat(until) - timedelta(days=args.days - 1)).isoformat()
    accounts = parse_accounts(args.accounts or os.environ.get("META_AD_ACCOUNTS", ""))
    dry_run = os.environ.get("DRY_RUN") == "1"

    total_rows = 0
    total_gasto = 0.0
    conn = None if dry_run else psycopg2.connect(database_url, cursor_factory=RealDictCursor)
    try:
        for account_id, account_name, currency in accounts:
            raw_rows = fetch_insights(token, version, account_id, since, until)
            parsed = []
            for row in raw_rows:
                item = parse_meta_insights_row(row, account_id, account_name, currency)
                if item:
                    parsed.append(item)
            print(f"{account_id} {account_name}: {len(raw_rows)} linhas brutas, {len(parsed)} normalizadas, {since}..{until}")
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
    print(f"OK: {total_rows} linhas dia/anuncio, gasto total {total_gasto:.2f} (moedas misturadas, ver por conta), dry_run={dry_run}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
