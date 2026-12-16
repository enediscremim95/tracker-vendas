"""Fase 2 — teste de integracao (banco de teste, sem producao, sem rede externa).

Sobe Postgres de teste (pgserver), sobe o Flask da branch fase 2,
roda sync_meta.py com fetch mockado (fixtures Meta), insere vendas
de teste, e confere o dashboard fase 2 (gasto x receita, ROAS, CPA,
divergencia). Rodar com o venv do tracker-test:
  ~/workspace/tracker-test/venv/bin/python tests/integration_fase2.py
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

WORK = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, WORK)
os.environ["DATABASE_URL"] = "postgresql://postgres@/tracker_fase2?host=/tmp/tracker-fase2-pgdata"
os.environ["DASHBOARD_TOKEN"] = "token-teste-fase2"
os.environ["META_ACCESS_TOKEN"] = "token-meta-teste"
os.environ["DRY_RUN"] = ""

import pgserver
import psycopg2

ok = True


def check(name, cond, detail=""):
    global ok
    print(("PASS" if cond else "FAIL"), "-", name, detail)
    ok = ok and bool(cond)
    return cond


# 1. Postgres de teste
srv = pgserver.get_server("/tmp/tracker-fase2-pgdata")
uri = srv.get_uri()
print("PG:", uri)
conn = psycopg2.connect(uri)
conn.autocommit = True
cur = conn.cursor()
cur.execute("DROP DATABASE IF EXISTS tracker_fase2")
cur.execute("CREATE DATABASE tracker_fase2")
conn.close()

# 2. Sobe o Flask (main.py chama init_db na importacao)
env = dict(os.environ)
env["DATABASE_URL"] = "postgresql://postgres@/tracker_fase2?host=/tmp/tracker-fase2-pgdata"
env["DASHBOARD_TOKEN"] = "token-teste-fase2"
proc = subprocess.Popen(
    [sys.executable, "main.py"], cwd=WORK, env=env,
    stdout=open(os.path.join(os.path.dirname(__file__), "app.log"), "w"),
    stderr=subprocess.STDOUT,
)
try:
    base = "http://127.0.0.1:5001"
    for _ in range(30):
        try:
            with urllib.request.urlopen(base + "/health", timeout=2) as r:
                if r.status == 200:
                    break
        except Exception:
            time.sleep(0.5)
    else:
        check("app subiu /health 200", False)
        raise SystemExit(1)
    check("app subiu /health 200", True)

    # 3. Sync Meta mockado: substitui fetch_insights por fixture
    import sync_meta
    fixture = json.load(open(os.path.join(WORK, "tests/fixtures/meta_insights_ad.json")))
    fixture2 = json.load(open(os.path.join(WORK, "tests/fixtures/meta_insights_ad_sem_compra.json")))
    sync_meta.fetch_insights = lambda token, version, account_id, since, until: [fixture, fixture2]
    sys.argv = ["sync_meta.py", "--days", "7", "--accounts", "825857545712992:CA 01 - SUBLIMANDO - PARANÁ:BRL"]
    check("sync_meta com fixture -> 0", sync_meta.main() == 0)

    db = psycopg2.connect(env["DATABASE_URL"])
    c = db.cursor()
    c.execute("SELECT plataforma, data, ad_account_id, ad_id, gasto, vendas_meta, receita_meta FROM ads_spend ORDER BY data")
    rows = c.fetchall()
    check("ads_spend tem 2 linhas Meta", len(rows) == 2, str(rows))
    check("gasto Meta 23.25 + 20.33", abs(sum(float(r[4]) for r in rows) - 43.58) < 0.01, str(rows))
    check("vendas_meta 2 na linha com compra", [r for r in rows if r[3] == "120252424329570267" and str(r[1]) == "2026-12-12"][0][5] == 2, str(rows))

    # 4. Sync de novo nao duplica (upsert)
    check("sync_meta repetido -> 0", sync_meta.main() == 0)
    c.execute("SELECT COUNT(*) FROM ads_spend")
    check("ainda 2 linhas apos re-sync", c.fetchone()[0] == 2)

    # 5. Linha Google via parse direto + UPSERT_SQL
    from ads_common import parse_google_gaql_row
    grow = parse_google_gaql_row(json.load(open(os.path.join(WORK, "tests/fixtures/google_gaql_ad.json"))))
    from sync_meta import UPSERT_SQL
    c.execute(UPSERT_SQL, grow)
    db.commit()
    c.execute("SELECT COUNT(*) FROM ads_spend WHERE plataforma='google'")
    n_google = c.fetchone()[0]
    check("1 linha Google", n_google == 1, f"google={n_google}")

    # 6. Vendas de teste: 1 paga ligada a campanha/anuncio do Meta.
    # Padrao novo da Sublimando (16/12/2026): utm_content e o NOME do
    # anuncio e o ID vai no utm_term.
    c.execute(
        "INSERT INTO vendas (plataforma, produto, valor, status, cliente_email, utm_source, utm_medium, utm_campaign, utm_content, utm_term, ad_id, order_id, criado_em) "
        "VALUES ('yampi','Kit Padrinho',199.90,'pago','teste@exemplo.com','facebook','cpc','CP - CBO - ECOMERCE - TOPO - kit padrinho','kit-padrinho-video-01','120252424329570267','120252424329570267','TEST-F2-001', NOW())"
    )
    db.commit()

    # 7. Dashboard fase 2
    with urllib.request.urlopen(base + "/dashboard?token=token-teste-fase2&periodo=30d", timeout=10) as resp:
        html = resp.read().decode()
        check("dashboard -> 200", resp.status == 200)
    for needle in [
        "Gasto por conta", "Por campanha", "Por anúncio",
        "CA 01 - SUBLIMANDO", "Sublimando - Search - Natal",
        "CP - CBO - ECOMERCE - TOPO - kit padrinho",
    ]:
        check(f"dashboard contem '{needle}'", needle in html)
    # ROAS da campanha do kit: receita 199.90 / gasto 43.58 = 4.59x (arredondado no HTML)
    check("dashboard mostra ROAS 4.59x", "4.59x" in html, "procurado 4.59x")
    db.close()
finally:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
    srv.cleanup()

print("RESULTADO GERAL:", "TUDO PASSOU" if ok else "HOUVE FALHA")
sys.exit(0 if ok else 1)
