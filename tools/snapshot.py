"""Gera uma prévia estática do painel (um único HTML com dados embutidos) em dist/preview.html.

Uso: .venv\\Scripts\\python.exe tools\\snapshot.py
Lê os dados pelas mesmas funções do servidor (usa o cache em data_cache/ quando recente).
Serve para ver o painel fora do computador local, por exemplo publicado como página privada.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

import api_app  # noqa: E402
import requests  # noqa: E402

STATIC = RAIZ / "static"
SAIDA = RAIZ / "dist" / "preview.html"


def main() -> None:
    dados = {nome: fn() for nome, fn in api_app.ABAS.items()}
    js = json.dumps(dados, ensure_ascii=False, default=str).replace("</", "<\\/")
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    # dados embutidos no lugar das chamadas à API; sem botão de atualizar
    app = app.replace("const r = await fetch(`/api/aba/${aba}`);",
                      "const r = { ok: true, json: async () => window.__SNAP[aba] };")
    quando = datetime.now().strftime("%d/%m/%Y %H:%M")
    html = html.replace('<link rel="stylesheet" href="/static/style.css">',
                        f"<style>{css}\n#refresh,.dl{{display:none}}</style>")
    html = html.replace("<title>Painel Macro — Brasil & EUA</title>",
                        "<title>Painel Macro — Brasil & EUA</title>\n<meta name=\"claude:search\" content=\""
                        "Painel macroeconômico de Brasil e EUA com abas de inflação, juros, atividade, setor externo "
                        "e EUA. Cards com o último dado e gráficos interativos Plotly com filtro de período e "
                        "seletor de visões. Prévia estática gerada a partir do painel local.\">")
    html = html.replace("· cache de 6h</p>", f"· prévia estática de {quando}</p>")
    html = html.replace('<script src="/static/app.js"></script>',
                        f"<script>window.__SNAP={js};</script>\n<script>{app}</script>")
    # Plotly embutido: o visualizador de artefatos pode não carregar scripts de CDN ("Plotly is not defined")
    tag = '<script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>'
    plotly = SAIDA.parent / "plotly-2.35.2.min.js"
    if not plotly.exists():
        SAIDA.parent.mkdir(exist_ok=True)
        r = requests.get("https://cdn.plot.ly/plotly-2.35.2.min.js", timeout=120)
        r.raise_for_status()
        plotly.write_bytes(r.content)
    html = html.replace(tag, "<script>" + plotly.read_text(encoding="utf-8").replace("\ufffd", "\\ufffd").replace("</script", "<\\/script") + "</script>")
    SAIDA.parent.mkdir(exist_ok=True)
    SAIDA.write_text(html, encoding="utf-8")
    print(f"{SAIDA} ({SAIDA.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
