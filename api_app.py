"""Dashboard Macro — Brasil & EUA.  Rodar: uvicorn api_app:app --host 0.0.0.0 --port 7860"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import macro_data as md

logging.basicConfig(level=logging.INFO)
STATIC = Path(__file__).resolve().parent / "static"
app = FastAPI(title="Dashboard Macro", version="1.0")
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# --------------------------------------------------------------------------- serialização
def ser(nome: str, df: pd.DataFrame) -> dict:
    return {"nome": nome, "fonte": md.fonte(df),
            "x": pd.to_datetime(df["data"]).dt.strftime("%Y-%m-%d").tolist(), "y": df["valor"].round(4).tolist()}


def chart(cid, titulo, unidade, series, tipo="line", **extra):
    return {"id": cid, "titulo": titulo, "unidade": unidade, "tipo": tipo,
            "series": [ser(n, d) for n, d in series.items()], **extra}


def views_chart(cid, titulo, views, **extra):
    """Card com seletor de visão: views = [(nome, unidade, tipo, {serie: df})]."""
    return {"id": cid, "titulo": titulo, "tipo": "views", **extra,
            "views": [{"nome": n, "unidade": u, "tipo": t, "series": [ser(k, d) for k, d in ss.items()]}
                      for n, u, t, ss in views]}


def kpi(label, df, casas=2, suf=""):
    if not len(df):  # fonte indisponível e sem dado salvo: mostra o card vazio, nunca valor inventado
        return {"label": label, "valor": None, "delta": None, "ref": "—", "casas": casas, "suf": suf}
    v = float(df["valor"].iloc[-1]); d = float(v - df["valor"].iloc[-2]) if len(df) > 1 else None
    return {"label": label, "valor": v, "delta": d, "ref": df["data"].iloc[-1].strftime("%m/%Y"),
            "casas": casas, "suf": suf}


def _ultimo(df, i=-1):
    return round(float(df["valor"].iloc[i]), 2) if len(df) >= abs(i) else None


def load(*keys):
    with ThreadPoolExecutor(max_workers=2) as ex:  # BCB devolve 502/503 com muita concorrência
        return dict(zip(keys, ex.map(md.get, keys)))


def aba(fn, keys):
    """Monta a aba e marca 'incompleto' se alguma fonte falhou (o cache da aba é retentado em 10 min)."""
    def build():
        out = fn()
        out["incompleto"] = md.houve_falha(*keys, "curva_di", "pesos_ipca", "focus_ipca", "curva_hist", "tesouro")
        return out
    return build


# --------------------------------------------------------------------------- abas
def _aberturas(s):
    """Cards por bloco (m/m e 12m) + tabela-resumo com o último dado de cada abertura."""
    ipca = s["ipca"]
    ipca12 = s[f"sgs:{md.IPCA_12M_OFICIAL}"]
    if not len(ipca12):
        ipca12 = md.acum_12m(ipca)
    cards, linhas = [], []

    def linha(bloco, nome, codigo, mm, a12):
        linhas.append({"bloco": bloco, "item": nome, "codigo_sgs": codigo,
                       "ref": mm["data"].iloc[-1].strftime("%m/%Y") if len(mm) else "—",
                       "mm_ultimo": _ultimo(mm), "mm_anterior": _ultimo(mm, -2), "acum_12m": _ultimo(a12),
                       "indisponivel": not len(mm)})

    linha("Índice cheio", "IPCA", 433, ipca, ipca12)
    for i, (bloco, itens) in enumerate(md.ABERTURAS.items()):
        mm = {nome: s[f"sgs:{c}"] for c, nome in itens.items()}
        a12 = {nome: md.acum_12m(d) for nome, d in mm.items()}
        for c, nome in itens.items():
            linha(bloco, nome, c, mm[nome], a12[nome])
        cards.append(views_chart(f"ipca_ab_{i}", f"IPCA — {bloco}", [
            ("Acumulado 12m", "% 12m", "line", {"IPCA": ipca12, **a12}),
            ("Variação mensal", "% m/m", "line", {"IPCA": ipca, **mm})], full=True))
    dif = s[f"sgs:{md.DIFUSAO}"]
    cards.append(views_chart("ipca_difusao", "IPCA — Índice de difusão", [
        ("Mensal e média móvel 12m", "% dos itens com alta", "line",
         {"Difusão": dif, "Média móvel 12m": md.media_movel(dif)})]))
    linhas.append({"bloco": "Difusão", "item": "Índice de difusão (% itens em alta)", "codigo_sgs": md.DIFUSAO,
                   "ref": dif["data"].iloc[-1].strftime("%m/%Y") if len(dif) else "—", "mm_ultimo": _ultimo(dif),
                   "mm_anterior": _ultimo(dif, -2), "acum_12m": _ultimo(md.media_movel(dif)),
                   "indisponivel": not len(dif)})
    tabela = {"id": "ipca_aberturas_tabela", "titulo": "Aberturas do IPCA — último dado", "tipo": "table", "full": True,
              "fonte": "BCB/SGS", "rows": linhas,
              "nota": "Difusão: coluna 12m = média móvel de 12 meses do índice (não é acumulado)."}
    return tabela, cards


COD_ABERTURAS = [f"sgs:{c}" for bloco in md.ABERTURAS.values() for c in bloco] + [f"sgs:{md.DIFUSAO}", f"sgs:{md.IPCA_12M_OFICIAL}"]
K_INFLACAO = ("ipca", "ipca15", "igpm", "inpc", "igpdi", "ipam", "ipcm", "inccm", *COD_ABERTURAS)
K_JUROS = ("selic_meta", "selic_ef", "cdi", "tjlp")
K_ATIVIDADE = ("ibc", "pib", "desoc", "caged", "pim", "pmc")
K_EXTERNO = ("ptax", "balanca", "reservas", "brent", "ferro", "soja", "tc_pib", "idp_pib", "tc_mensal", "reer")
K_EUA = ("cpi", "core_cpi", "pce", "core_pce", "fedfunds", "payroll", "unrate", "u6", "civpart", "emratio", "ahe",
         "gdp", "c_pce", "c_inv", "c_gov", "c_nx")


def aba_inflacao():
    s = load(*K_INFLACAO)
    i12, i15, g12 = md.acum_12m(s["ipca"]), md.acum_12m(s["ipca15"]), md.acum_12m(s["igpm"])
    inpc12, gdi12 = md.acum_12m(s["inpc"]), md.acum_12m(s["igpdi"])
    igp_mm = {"IGP-M": s["igpm"], "IPA-M (60%)": s["ipam"], "IPC-M (30%)": s["ipcm"], "INCC-M (10%)": s["inccm"]}
    nuc_mm = {nome: s[f"sgs:{c}"] for c, nome in md.NUCLEOS_MEDIA.items()}
    media_nuc = md.media_series(list(nuc_mm.values()), "BCB/SGS (média de 5 núcleos)")
    livres, monit = s["sgs:11428"], s["sgs:4449"]
    focus = md.focus_ipca()
    pesos = md.get_pesos_ipca().copy()
    pesos["contribuicao_pp"] = (pesos["peso"] * pesos["variacao"] / 100).round(4)
    tabela, ab_cards = _aberturas(s)
    return {
        "kpis": [kpi("IPCA 12m", i12, suf="%"), kpi("Média núcleos 12m", md.acum_12m(media_nuc), suf="%"),
                 kpi("IPCA-15 12m", i15, suf="%"), kpi("IGP-M 12m", g12, suf="%"),
                 kpi("Focus IPCA ano corrente", focus["Ano corrente"], suf="%"),
                 kpi("Focus IPCA 12m à frente", focus["12 meses à frente"], suf="%")],
        "charts": [
            chart("inflacao_12m", "Inflação acumulada em 12 meses", "%",
                  {"IPCA": i12, "INPC": inpc12, "IPCA-15": i15, "IGP-M": g12, "IGP-DI": gdi12}),
            chart("inflacao_mensal", "Variação mensal", "% m/m", {"IPCA": s["ipca"], "IPCA-15": s["ipca15"]}, "bar"),
            {"id": "ipca_pesos", "titulo": "IPCA — pesos por grupo", "tipo": "pie", "unidade": "%",
             "fonte": md.fonte(pesos), "rows": pesos.drop(columns="fonte").to_dict("records")},
            {"id": "ipca_contrib", "titulo": "Contribuição para o IPCA do mês", "tipo": "hbar", "unidade": "p.p.",
             "fonte": md.fonte(pesos), "rows": pesos.drop(columns="fonte").to_dict("records")},
            views_chart("ipca_livres_monit", "IPCA — preços livres x monitorados", [
                ("Acumulado 12m", "% 12m", "line", {"IPCA": i12, "Livres": md.acum_12m(livres), "Monitorados": md.acum_12m(monit)}),
                ("Variação mensal", "% m/m", "line", {"IPCA": s["ipca"], "Livres": livres, "Monitorados": monit})]),
            views_chart("nucleos_media", "Média dos núcleos (EX0, EX3, MS, DP, P55)", [
                ("Acumulado 12m", "% 12m", "line", {"IPCA": i12, "Média dos núcleos": md.acum_12m(media_nuc)}),
                ("Variação mensal", "% m/m", "line", {"IPCA": s["ipca"], "Média dos núcleos": media_nuc}),
                ("Núcleos — 12m", "% 12m", "line", {n: md.acum_12m(d) for n, d in nuc_mm.items()})]),
            views_chart("igpm_componentes", "IGP-M — componentes (IPA, IPC, INCC)", [
                ("Acumulado 12m", "% 12m", "line", {n: md.acum_12m(d) for n, d in igp_mm.items()}),
                ("Variação mensal", "% m/m", "line", igp_mm)],
                nota="Pesos no IGP-M: IPA 60%, IPC 30%, INCC 10%."),
            chart("focus_ipca", "Expectativas de mercado para o IPCA — mediana do Focus", "%", focus,
                  nota="Ano corrente/seguinte/dois à frente: IPCA do ano-calendário. 12 meses à frente: série suavizada."),
            tabela, *ab_cards,
        ]}


def _mensal_ultimo(df):
    if not len(df):
        return df
    s_ = df.set_index("data")["valor"].resample("MS").last().dropna()
    return pd.DataFrame({"data": s_.index, "valor": s_.values, "fonte": md.fonte(df)})


def _real(nominal, inflacao, fonte):
    """Juro real = (1+nominal)/(1+inflação) - 1, mês a mês."""
    if not len(nominal) or not len(inflacao):
        return md.SERIE_VAZIA
    j = pd.concat([nominal.set_index("data")["valor"], inflacao.set_index("data")["valor"]], axis=1, join="inner").dropna()
    r = ((1 + j.iloc[:, 0] / 100) / (1 + j.iloc[:, 1] / 100) - 1) * 100
    return pd.DataFrame({"data": r.index, "valor": r.values, "fonte": fonte})


def _spread(a, b, fonte):
    if not len(a) or not len(b):
        return md.SERIE_VAZIA
    j = pd.concat([a.set_index("data")["valor"], b.set_index("data")["valor"]], axis=1, join="inner").dropna()
    return pd.DataFrame({"data": j.index, "valor": (j.iloc[:, 0] - j.iloc[:, 1]).values * 100, "fonte": fonte})


def aba_juros():
    s = load(*K_JUROS)
    di = md.curva_di()
    hist = md.curva_hist()
    td = md.tesouro()
    focus12 = _mensal_ultimo(md.focus_ipca()["12 meses à frente"])
    ipca12 = md.acum_12m(md.get("ipca"))
    di1 = hist["1 ano"]
    real_exante = _real(_mensal_ultimo(di1), focus12, "B3 (DI 1 ano) e BCB/Focus (IPCA 12m)")
    real_selic = _real(_mensal_ultimo(s["selic_meta"]), focus12, "BCB/SGS 432 e BCB/Focus")
    incl = {"10 anos − 1 ano": _spread(hist["10 anos"], hist["1 ano"], "B3 TaxaSwap"),
            "5 anos − 1 ano": _spread(hist["5 anos"], hist["1 ano"], "B3 TaxaSwap"),
            "2 anos − 6 meses": _spread(hist["2 anos"], hist["6 meses"], "B3 TaxaSwap")}
    td_m = {k: _mensal_ultimo(v) for k, v in td.items()}
    vazio = md.SERIE_VAZIA
    return {
        "kpis": [kpi("Selic meta", s["selic_meta"], suf="%"), kpi("CDI", s["cdi"], suf="%"),
                 kpi("DI 1 ano", di1, suf="%"), kpi("Juro real ex-ante (DI 1a)", real_exante, suf="%"),
                 kpi("Inflação implícita 5a", td.get("Inflação implícita 5 anos", vazio), suf="%"),
                 kpi("Inclinação 10a−1a", incl["10 anos − 1 ano"], 0, " bp")],
        "charts": [
            chart("selic", "Selic e CDI", "% a.a.",
                  {"Selic meta": s["selic_meta"], "Selic efetiva": s["selic_ef"], "CDI": s["cdi"]}),
            {"id": "curva_di", "titulo": "Curva de juros DI x Pré — estrutura a termo", "tipo": "curve",
             "unidade": "% a.a. (252)", "fonte": md.fonte(di),
             "rows": di.drop(columns="fonte").round(4).to_dict("records")},
            chart("di_vertices", "Juros DI x Pré por vértice — fim de mês", "% a.a. (252)", hist, full=True,
                  nota="Último pregão de cada mês; taxas interpoladas linearmente nos vértices."),
            chart("inclinacao", "Inclinação da curva DI x Pré", "bp", incl,
                  nota="Diferença entre vértices, em pontos-base. Positiva = curva positivamente inclinada."),
            chart("juro_real", "Juro real ex-ante", "% a.a.",
                  {"DI 1 ano − Focus 12m": real_exante, "Selic meta − Focus 12m": real_selic,
                   "IPCA+ 3 anos (Tesouro)": td_m.get("IPCA+ 3 anos", vazio),
                   "IPCA+ 5 anos (Tesouro)": td_m.get("IPCA+ 5 anos", vazio)},
                  nota="Real = (1+nominal)/(1+inflação esperada) − 1. IPCA+ = NTN-B Principal interpolada no prazo."),
            chart("inflacao_implicita", "Inflação implícita (Prefixado x IPCA+) vs. expectativas", "% a.a.",
                  {"Implícita 3 anos": td_m.get("Inflação implícita 3 anos", vazio),
                   "Implícita 5 anos": td_m.get("Inflação implícita 5 anos", vazio),
                   "Focus IPCA 12m": focus12, "IPCA 12m (realizado)": ipca12},
                  nota="Breakeven = (1+Prefixado)/(1+IPCA+) − 1, títulos do Tesouro Direto interpolados no prazo. Inclui prêmio de risco."),
            chart("tjlp", "TJLP", "% a.a.", {"TJLP": s["tjlp"]}),
        ]}


K_FISCAL = ("nfsp_nominal", "nfsp_primario", "nfsp_juros", "dbgg", "dlsp")


def _neg(df):
    return df.assign(valor=-df["valor"]) if len(df) else df


def aba_fiscal():
    s = load(*K_FISCAL)
    # o BCB publica NFSP (positivo = déficit); no painel, resultado = −NFSP (positivo = superávit)
    prim, nom, juros = _neg(s["nfsp_primario"]), _neg(s["nfsp_nominal"]), _neg(s["nfsp_juros"])
    return {
        "kpis": [kpi("Resultado primário 12m", prim, 2, "% PIB"), kpi("Juros nominais 12m", juros, 2, "% PIB"),
                 kpi("Resultado nominal 12m", nom, 2, "% PIB"), kpi("Dívida bruta (DBGG)", s["dbgg"], 1, "% PIB"),
                 kpi("Dívida líquida (DLSP)", s["dlsp"], 1, "% PIB")],
        "charts": [
            chart("resultado_fiscal", "Resultado do setor público consolidado — acumulado em 12 meses", "% do PIB",
                  {"Primário": prim, "Juros nominais": juros, "Nominal": nom}, full=True,
                  nota="Positivo = superávit. Nominal = primário + juros. Fonte: NFSP do BCB com sinal invertido."),
            chart("dividas", "Dívida pública", "% do PIB",
                  {"Dívida bruta do governo geral (DBGG)": s["dbgg"], "Dívida líquida do setor público (DLSP)": s["dlsp"]},
                  full=True, nota="DBGG pela metodologia de 2008 do BCB."),
            chart("primario_barras", "Resultado primário — acumulado em 12 meses", "% do PIB", {"Primário": prim}, "bar"),
            chart("divida_var", "Variação da dívida bruta em 12 meses", "p.p. do PIB",
                  {"DBGG": md.diff(s["dbgg"]).assign(valor=lambda d: d["valor"].rolling(12).sum()).dropna()}, "bar"),
        ]}


K_CREDITO = ("cred_pj", "cred_pf", "cred_livres", "cred_direc", "cred_pib", "concessoes", "juros_cred",
             "juros_pj", "juros_pf", "juros_livres", "spread", "inad", "inad_pj", "inad_pf")


def _soma(a, b, fonte):
    if not len(a) or not len(b):
        return md.SERIE_VAZIA
    j = pd.concat([a.set_index("data")["valor"], b.set_index("data")["valor"]], axis=1, join="inner").dropna()
    return pd.DataFrame({"data": j.index, "valor": j.sum(axis=1).values, "fonte": fonte})


def _bi(df):
    return df.assign(valor=df["valor"] / 1000) if len(df) else df


def aba_credito():
    s = load(*K_CREDITO)
    total = _soma(s["cred_pf"], s["cred_pj"], "BCB/SGS 20540+20541")
    ipca = md.get("ipca")
    real = lambda d: md._out(  # noqa: E731  crescimento real a/a do saldo, deflacionado pelo IPCA 12m
        ((1 + md.yoy(d).set_index("data")["valor"] / 100) / (1 + md.acum_12m(ipca).set_index("data")["valor"] / 100) - 1).dropna() * 100,
        md.fonte(d)) if len(d) and len(ipca) else md.SERIE_VAZIA
    return {
        "kpis": [kpi("Saldo de crédito", _bi(total), 0, " bi"), kpi("Crédito / PIB", s["cred_pib"], 1, "%"),
                 kpi("Saldo a/a (nominal)", md.yoy(total), 1, "%"), kpi("Juros médios", s["juros_cred"], 1, "% a.a."),
                 kpi("Spread médio", s["spread"], 1, "p.p."), kpi("Inadimplência", s["inad"], 2, "%")],
        "charts": [
            views_chart("cred_saldo", "Saldo de crédito do SFN", [
                ("Crescimento a/a — nominal", "% a/a", "line",
                 {"Total": md.yoy(total), "Livres": md.yoy(s["cred_livres"]), "Direcionados": md.yoy(s["cred_direc"]),
                  "PF": md.yoy(s["cred_pf"]), "PJ": md.yoy(s["cred_pj"])}),
                ("Crescimento a/a — real (IPCA)", "% a/a", "line",
                 {"Total": real(total), "PF": real(s["cred_pf"]), "PJ": real(s["cred_pj"])}),
                ("Saldo — livres x direcionados", "R$ bilhões", "line",
                 {"Livres": _bi(s["cred_livres"]), "Direcionados": _bi(s["cred_direc"])}),
                ("Saldo — PF x PJ", "R$ bilhões", "line", {"PF": _bi(s["cred_pf"]), "PJ": _bi(s["cred_pj"])})], full=True),
            chart("cred_pib", "Crédito / PIB", "% do PIB", {"Crédito/PIB": s["cred_pib"]}),
            views_chart("concessoes", "Concessões de crédito", [
                ("Média móvel 12m, a/a", "% a/a", "line", {"Concessões": md.yoy(md.soma_12m(s["concessoes"]))}),
                ("Mensal", "R$ bilhões", "bar", {"Concessões": _bi(s["concessoes"])})],
                nota="a/a calculado sobre a soma de 12 meses, para tirar a sazonalidade."),
            chart("juros_cred", "Taxa média de juros das operações de crédito", "% a.a.",
                  {"Total": s["juros_cred"], "PF": s["juros_pf"], "PJ": s["juros_pj"], "Recursos livres": s["juros_livres"]},
                  full=True),
            chart("spread", "Spread médio das operações de crédito", "p.p.", {"Spread": s["spread"]}),
            chart("inadimplencia", "Inadimplência (atraso acima de 90 dias)", "% da carteira",
                  {"Total": s["inad"], "PF": s["inad_pf"], "PJ": s["inad_pj"]}),
        ]}


def aba_atividade():
    s = load(*K_ATIVIDADE)
    # SGS 28763 é o ESTOQUE de empregos formais; o saldo mensal é a variação
    s["caged"] = md.diff(s["caged"])
    tt = lambda c: md.pib_serie(c, "t/t-1 (dessaz.)")  # noqa: E731
    aa = lambda c: md.pib_serie(c, "a/a")  # noqa: E731
    demanda = ["PIB", "Consumo das famílias", "Consumo do governo", "FBCF (investimento)", "Exportações", "Importações"]
    oferta = ["PIB", "Agropecuária", "Indústria", "Serviços"]
    pms = md.pms()
    ip = {k: md.get_ipea(k) for k in md.IPEA}
    return {
        "kpis": [kpi("PIB t/t-1 (dessaz.)", tt("PIB"), 1, "%"), kpi("PIB a/a", aa("PIB"), 1, "%"),
                 kpi("IBC-Br", s["ibc"], 1), kpi("Desocupação", s["desoc"], 1, "%"),
                 kpi("CAGED", s["caged"], 0), kpi("NUCI indústria (FGV)", ip["nuci_fgv"], 1, "%")],
        "charts": [
            views_chart("pib_real", "PIB real — variação trimestral", [
                ("Trimestre contra trimestre anterior (dessaz.)", "% t/t-1", "bar", {"PIB": tt("PIB")}),
                ("Contra mesmo trimestre do ano anterior", "% a/a", "bar", {"PIB": aa("PIB")})], full=True),
            views_chart("pib_demanda", "PIB — componentes da demanda", [
                ("Contra mesmo trimestre do ano anterior", "% a/a", "line", {c: aa(c) for c in demanda}),
                ("Trimestre contra trimestre anterior (dessaz.)", "% t/t-1", "line", {c: tt(c) for c in demanda})]),
            views_chart("pib_oferta", "PIB — setores (ótica da oferta)", [
                ("Contra mesmo trimestre do ano anterior", "% a/a", "line", {c: aa(c) for c in oferta}),
                ("Trimestre contra trimestre anterior (dessaz.)", "% t/t-1", "line", {c: tt(c) for c in oferta})]),
            chart("ibc_br", "IBC-Br (dessazonalizado)", "Índice", {"IBC-Br": s["ibc"]}),
            chart("pib_12m", "PIB nominal acumulado em 12 meses", "R$ milhões", {"PIB 12m": md.soma_12m(s["pib"])}),
            chart("pim_pmc", "Indústria, varejo e serviços — variação interanual", "% a/a",
                  {"PIM": md.yoy(s["pim"]), "PMC": md.yoy(s["pmc"]), "PMS": md.yoy(pms["Volume"])}, full=True),
            chart("pms", "Volume de serviços — PMS (dessazonalizado)", "Índice (2022=100)", {"PMS": pms["Volume (dessaz.)"]}),
            chart("nuci", "Utilização da capacidade instalada — indústria (FGV, sem ajuste sazonal)", "%", {"NUCI": ip["nuci_fgv"]}),
            views_chart("confianca", "Confiança", [
                ("Empresário industrial — ICEI (CNI)", "pontos (50 = neutro)", "line", {"ICEI": ip["icei_cni"]}),
                ("Construção — ICST (FGV, dessaz.)", "pontos (100 = neutro)", "line", {"ICST": ip["icst_fgv"]}),
                ("Consumidor — ICC (Fecomercio SP)", "pontos", "line", {"ICC": ip["icc_fecomercio"]})],
                nota="Confiança do consumidor e da indústria da FGV não têm API aberta; usamos CNI e Fecomercio SP."),
            chart("desocupacao", "Taxa de desocupação — PNAD Contínua", "%", {"Desocupação": s["desoc"]}),
            chart("caged", "Saldo do Novo CAGED", "Vagas", {"Saldo CAGED": s["caged"]}, "bar"),
        ]}


def aba_externo():
    s = load(*K_EXTERNO)
    vols = {f"{j}d": md.vol_realizada(s["ptax"], j) for j in (21, 63, 126, 252)}
    return {
        "kpis": [kpi("PTAX", s["ptax"], 4), kpi("Conta corrente 12m", s["tc_pib"], 2, "% PIB"),
                 kpi("IDP 12m", s["idp_pib"], 2, "% PIB"), kpi("Câmbio real efetivo", s["reer"], 1),
                 kpi("Balança (mês)", s["balanca"], 0, " mi"), kpi("Reservas", s["reservas"], 0, " mi"),
                 kpi("Brent", s["brent"], 2)],
        "charts": [
            chart("ptax", "Dólar PTAX venda (R$/US$)", "R$", {"PTAX venda": s["ptax"]}),
            chart("tc_idp", "Conta corrente e investimento direto no país — acumulados em 12 meses", "% do PIB",
                  {"Transações correntes": s["tc_pib"], "Investimento direto no país": s["idp_pib"],
                   "IDP + transações correntes": _soma(s["tc_pib"], s["idp_pib"], "BCB/SGS 23079+23080")},
                  full=True, nota="IDP + conta corrente > 0: o investimento direto financia todo o déficit externo."),
            views_chart("tc_mensal", "Transações correntes", [
                ("Saldo mensal", "US$ milhões", "bar", {"Transações correntes": s["tc_mensal"]}),
                ("Acumulado em 12 meses", "US$ milhões", "line", {"Transações correntes 12m": md.soma_12m(s["tc_mensal"])})]),
            chart("reer", "Taxa de câmbio real efetiva (IPCA)", "Índice (jun/1994 = 100)", {"Câmbio real efetivo": s["reer"]},
                  nota="Alta = real mais depreciado em termos reais, ponderado pelos parceiros comerciais."),
            views_chart("vol_ptax", "Volatilidade realizada anualizada do câmbio",
                        [(f"Janela {k}", "% a.a.", "line", {f"Vol. {k}": d}) for k, d in vols.items()]),
            chart("balanca", "Balança comercial — saldo mensal", "US$ milhões", {"Saldo": s["balanca"]}, "bar"),
            chart("reservas", "Reservas internacionais", "US$ milhões", {"Reservas": s["reservas"]}),
            chart("commodities", "Commodities (média mensal)", "US$", {
                "Brent (US$/bbl)": md.mensal(s["brent"]), "Minério de ferro (US$/t)": md.mensal(s["ferro"]),
                "Soja (US$/t)": md.mensal(s["soja"])}, base100=True, full=True),
        ]}


def aba_eua():
    s = load(*K_EUA)
    infl = {"CPI": md.yoy(s["cpi"]), "Core CPI": md.yoy(s["core_cpi"]),
            "PCE": md.yoy(s["pce"]), "Core PCE": md.yoy(s["core_pce"])}
    nfp = md.diff(s["payroll"])
    contrib = chart("pib_eua_contrib", "PIB real dos EUA — contribuições para o crescimento", "p.p. (anualizado)",
                    {"Consumo (PCE)": s["c_pce"], "Investimento privado": s["c_inv"], "Governo": s["c_gov"],
                     "Exportações líquidas": s["c_nx"], "PIB (% t/t anualizado)": s["gdp"]}, "stack", full=True,
                    nota="Mesmo formato do release do BEA: barras somam o crescimento do PIB (linha), em taxa anualizada.")
    contrib["series"][-1]["linha"] = True
    return {
        "kpis": [kpi("PIB t/t anualizado", s["gdp"], 1, "%"), kpi("Desemprego (U-3)", s["unrate"], 1, "%"),
                 kpi("NFP (var. mensal)", nfp, 0, "k"), kpi("Salário/hora a/a", md.yoy(s["ahe"]), 1, "%"),
                 kpi("CPI a/a", infl["CPI"], suf="%"), kpi("Core PCE a/a", infl["Core PCE"], suf="%"),
                 kpi("Fed Funds", s["fedfunds"], suf="%")],
        "charts": [
            contrib,
            chart("inflacao_eua", "Inflação americana — variação interanual", "% a/a", infl, full=True),
            views_chart("nfp", "Non-Farm Payroll — criação de vagas", [
                ("Variação mensal", "Milhares", "bar", {"Criação de vagas": nfp}),
                ("Média móvel 3 meses", "Milhares", "line", {"Média 3m": md.media_movel(nfp, 3)})]),
            chart("desemprego_eua", "Taxa de desemprego", "%", {"U-3 (oficial)": s["unrate"], "U-6 (ampla)": s["u6"]}),
            chart("participacao_eua", "Participação na força de trabalho e emprego/população", "%",
                  {"Participação": s["civpart"], "Emprego/população": s["emratio"]}),
            chart("salario_eua", "Salário médio por hora (setor privado) — variação interanual", "% a/a",
                  {"Salário/hora": md.yoy(s["ahe"]), "Core PCE": infl["Core PCE"]},
                  nota="Salário acima da inflação de núcleo = ganho real."),
            chart("fed_funds", "Fed Funds Effective Rate", "% a.a.", {"Fed Funds": s["fedfunds"]}),
        ]}


ABAS = {"inflacao": aba(aba_inflacao, K_INFLACAO), "juros": aba(aba_juros, (*K_JUROS, "ipca")),
        "fiscal": aba(aba_fiscal, K_FISCAL),
        "credito": aba(aba_credito, (*K_CREDITO, "ipca")),
        "atividade": aba(aba_atividade, (*K_ATIVIDADE, "pib_trim", "pms", *(f"ipea:{k}" for k in md.IPEA))),
        "externo": aba(aba_externo, K_EXTERNO), "eua": aba(aba_eua, K_EUA)}


# --------------------------------------------------------------------------- rotas
@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/aba/{nome}")
def api_aba(nome: str):
    if nome not in ABAS:
        raise HTTPException(404, "Aba inexistente")
    return md.cached(f"aba:{nome}", ABAS[nome])


_last_refresh = 0.0
REFRESH_COOLDOWN = 600  # evita que visitantes martelem as APIs públicas


@app.post("/api/refresh")
def api_refresh():
    global _last_refresh
    if time.time() - _last_refresh < REFRESH_COOLDOWN:
        return {"status": "cache recente — mantido"}
    _last_refresh = time.time()
    md.clear_cache()
    return {"status": "cache limpo"}
