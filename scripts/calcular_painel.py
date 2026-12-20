"""
Recalcula todos os números do painel a partir do Neon e grava em painel.cache_painel
(o mesmo que a etapa "calcular" do cron/botão faz na Vercel). Útil na primeira vez
e para testar no PC.

Uso (na pasta C:\\projetos):   python scripts\\calcular_painel.py
"""
import os
import sys
import time

PASTA = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PASTA)
sys.path.insert(0, os.path.join(PASTA, "scripts"))
os.chdir(PASTA)  # o config.py lê o .env da pasta atual

import warnings  # noqa: E402
warnings.filterwarnings("ignore")

from testar_projuris import ler_env  # noqa: E402
from app.projuris import banco  # noqa: E402
from app import painel_calculo  # noqa: E402

env = ler_env(os.path.join(PASTA, ".env"))
t0 = time.time()
with banco.conectar(env["NEON_DATABASE_URL"]) as con:
    r = painel_calculo.recalcular(con)
print("Fontes lidas do Neon:", r["fontes"])
print("Calculados:", ", ".join(r["calculados"]))
if r["erros"]:
    print("ERROS:")
    for k, v in r["erros"].items():
        print(f"   {k}: {v}")
with banco.conectar(env["NEON_DATABASE_URL"]) as con, con.cursor() as cur:
    cur.execute("SELECT chave, pg_size_pretty(length(dados::text)::bigint), gerado_em FROM painel.cache_painel ORDER BY chave")
    print("\nCache no Neon:")
    for chave, tamanho, gerado in cur.fetchall():
        print(f"   {chave:18s} {tamanho:>8s}  {gerado:%d/%m/%Y %H:%M}")
print(f"\nConcluído em {time.time() - t0:.0f}s.")
