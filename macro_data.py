"""ETL e transformações das séries macro (Brasil & EUA).

Fontes sem chave de API:
    BCB/SGS    https://api.bcb.gov.br/dados/serie/bcdata.sgs.{codigo}/dados
    IBGE/SIDRA https://apisidra.ibge.gov.br  (pesos/variação do IPCA por grupo)
    FRED       https://api.stlouisfed.org (com FRED_API_KEY) ou CSV público
    Curva DI   arquivo TaxaSwap da B3
Nunca há dados simulados: se uma fonte falha, usa-se o último dado real salvo em disco
(data_cache/); se nunca houve download, a série fica vazia (fonte="Indisponível").
"""
from __future__ import annotations

import io
import logging
import os
import pickle
import time
import zipfile
from urllib.parse import quote
from datetime import date, timedelta
from pathlib import Path
from threading import Lock

import numpy as np
import pandas as pd
import requests

LOGGER = logging.getLogger(__name__)


def _load_dotenv(path: str = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")) -> None:
    """Carrega .env local (sem dependência extra). No Render, use Environment Variables."""
    if os.path.exists(path):
        for linha in open(path, encoding="utf-8"):
            if "=" in linha and not linha.lstrip().startswith("#"):
                k, v = linha.strip().split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()

# Aberturas do IPCA (SGS). Todas em % m/m, exceto difusão (% de itens com alta).
ABERTURAS = {
    "Grupos": {1635: "Alimentação e bebidas", 1636: "Habitação", 1637: "Artigos de residência",
               1638: "Vestuário", 1639: "Transportes", 1640: "Comunicação",
               1641: "Saúde e cuidados pessoais", 1642: "Despesas pessoais", 1643: "Educação"},
    "Serviços, industriais e alimentação": {10844: "Serviços", 27863: "Bens industriais",
                                            27864: "Alimentação no domicílio"},
    "Núcleos": {4466: "IPCA-MS", 11426: "IPCA-MA", 16122: "IPCA-DP", 28750: "IPCA-P55",
                11427: "IPCA-EX0", 16121: "IPCA-EX1", 27839: "IPCA-EX3", 28751: "IPCA-EXFE"},
    "Outras classificações": {11428: "Livres", 4449: "Monitorados", 4447: "Comercializáveis",
                              4448: "Não comercializáveis", 10843: "Bens não duráveis",
                              10842: "Bens semiduráveis", 10841: "Bens duráveis"},
}
DIFUSAO = 21379
IPCA_12M_OFICIAL = 13522
TIMEOUT = 45
HEADERS = {"User-Agent": "macro-dashboard/1.0"}
CACHE_TTL = 6 * 3600

SGS = {
    "ipca": 433, "ipca15": 7478, "igpm": 189, "selic_meta": 432, "selic_ef": 1178,
    "ibc": 24364, "pib": 4380, "desoc": 24369, "caged": 28763, "pim": 21859, "pmc": 1455,
    "ptax": 1, "balanca": 22707, "reservas": 3546,
    # inflação — índices adicionais e componentes do IGP-M (FGV): IGP-M = 60% IPA + 30% IPC + 10% INCC
    "inpc": 188, "igpdi": 190, "ipam": 7450, "ipcm": 7453, "inccm": 7456,
    # juros
    "cdi": 4389, "tjlp": 256,
    # fiscal — setor público consolidado, NFSP acumulada em 12 meses (% PIB; positivo = déficit) e dívidas (% PIB)
    # identidade conferida: 5727 (nominal) = 5793 (primário) + 5760 (juros nominais)
    "nfsp_nominal": 5727, "nfsp_primario": 5793, "nfsp_juros": 5760, "dbgg": 13762, "dlsp": 4513,
    # crédito (SFN) — saldos em R$ milhões; somas conferidas: PF+PJ = livres+direcionados = total
    "cred_pj": 20540, "cred_pf": 20541, "cred_livres": 20542, "cred_direc": 20593, "cred_pib": 20622,
    "concessoes": 20631, "juros_cred": 20714, "juros_pj": 20715, "juros_pf": 20716, "juros_livres": 20717,
    "spread": 20783, "inad": 21082, "inad_pj": 21083, "inad_pf": 21084,
    # setor externo — BPM6: transações correntes e IDP acumulados em 12 meses (% PIB); câmbio real efetivo (IPCA, jun/94=100)
    "tc_pib": 23079, "idp_pib": 23080, "tc_mensal": 22701, "reer": 11752,
}
# Média dos núcleos acompanhada pelo BCB no RTI: EX0, EX3, MS, DP e P55 (% m/m)
NUCLEOS_MEDIA = {11427: "IPCA-EX0", 27839: "IPCA-EX3", 4466: "IPCA-MS", 16122: "IPCA-DP", 28750: "IPCA-P55"}
SGS_DIARIAS = {1, 432, 1178, 4389}  # SGS limita séries diárias a janelas de 10 anos
FRED = {
    "cpi": "CPIAUCSL", "core_cpi": "CPILFESL", "pce": "PCEPI", "core_pce": "PCEPILFE",
    "fedfunds": "FEDFUNDS", "payroll": "PAYEMS", "brent": "DCOILBRENTEU",
    "ferro": "PIORECRUSDM", "soja": "PSOYBUSDM",
    # mercado de trabalho (BLS: household survey e establishment survey)
    "unrate": "UNRATE", "u6": "U6RATE", "civpart": "CIVPART", "emratio": "EMRATIO", "ahe": "CES0500000003",
    # PIB real (BEA): % t/t anualizada e contribuições em p.p. (somam o PIB)
    "gdp": "A191RL1Q225SBEA", "c_pce": "DPCERY2Q224SBEA", "c_inv": "A006RY2Q224SBEA",
    "c_gov": "A822RY2Q224SBEA", "c_nx": "A019RY2Q224SBEA",
}

# --------------------------------------------------------------------------- cache
_cache: dict[str, tuple[float, object]] = {}
_lock = Lock()


RETRY_TTL = 10 * 60  # série que caiu no último dado salvo (ou indisponível) é retentada em 10 min
INDISPONIVEL = "Indisponível"
DISK = Path(__file__).resolve().parent / "data_cache"
_falhas: set[str] = set()
_refresh_em = 0.0  # após /api/refresh, arquivos salvos antes deste instante não valem como "recentes"  # chaves cuja última tentativa de download falhou


class Fallback(pd.DataFrame):
    """Marcador: DataFrame vindo do disco (fonte falhou agora) — retentar logo."""


def _incompleto(val) -> bool:
    if isinstance(val, Fallback):
        return True
    if isinstance(val, pd.DataFrame):
        return len(val) == 0
    if isinstance(val, dict):  # payload de aba
        return bool(val.get("incompleto"))
    return False


def cached(key: str, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < (RETRY_TTL if _incompleto(hit[1]) else CACHE_TTL):
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (now, val)
    return val


def _disk_path(key: str) -> Path:
    return DISK / (key.replace(":", "_") + ".pkl")


def _salvar(key: str, df: pd.DataFrame) -> None:
    try:
        DISK.mkdir(exist_ok=True)
        tmp = _disk_path(key).with_suffix(".tmp")
        with open(tmp, "wb") as f:
            pickle.dump(pd.DataFrame(df), f)
        tmp.replace(_disk_path(key))
    except OSError as exc:
        LOGGER.warning("Não salvou %s em disco: %s", key, exc)


def _carregar(key: str) -> pd.DataFrame | None:
    try:
        with open(_disk_path(key), "rb") as f:
            return pickle.load(f)
    except (OSError, pickle.UnpicklingError, EOFError):
        return None


def com_persistencia(key: str, fetch, vazio: pd.DataFrame) -> pd.DataFrame:
    """Baixa da fonte; se falhar, devolve o último dado real salvo; se não houver, `vazio`.
    Se o arquivo salvo tem menos de CACHE_TTL (ex.: servidor reiniciado), usa-o sem ir à fonte."""
    p = _disk_path(key)
    if p.exists() and time.time() - p.stat().st_mtime < CACHE_TTL and p.stat().st_mtime > _refresh_em:
        recente = _carregar(key)
        if recente is not None and len(recente):
            _falhas.discard(key)
            return recente
    try:
        df = fetch()
        _salvar(key, df)
        _falhas.discard(key)
        return df
    except Exception as exc:  # noqa: BLE001
        _falhas.add(key)
        antigo = _carregar(key)
        if antigo is not None and len(antigo):
            LOGGER.warning("Fonte falhou para %s: %s — usando último dado salvo", key, exc)
            return Fallback(antigo)
        LOGGER.error("Fonte falhou para %s: %s — sem dado salvo, série indisponível", key, exc)
        return vazio


def houve_falha(*keys: str) -> bool:
    return any(k in _falhas for k in keys)


def fonte(df: pd.DataFrame) -> str:
    return str(df["fonte"].iloc[0]) if len(df) else INDISPONIVEL


_bcb_lock = Lock()
_bcb_ultimo = 0.0
BCB_INTERVALO = 0.6  # segundos entre chamadas ao BCB: rajadas disparam 502/503 e páginas de bloqueio


def _http_get(url: str, params: dict | None = None, tentativas: int = 5, timeout: int = TIMEOUT,
              json: bool = False):
    """GET com retry e backoff exponencial (BCB devolve 502/503, timeouts e às vezes HTML no lugar
    de JSON; FRED oscila). Com json=True devolve o JSON já validado."""
    global _bcb_ultimo
    for i in range(tentativas):
        try:
            if "bcb.gov.br" in url:  # serializa e espaça as chamadas ao BCB
                with _bcb_lock:
                    espera = _bcb_ultimo + BCB_INTERVALO - time.time()
                    if espera > 0:
                        time.sleep(espera)
                    _bcb_ultimo = time.time()
            r = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
            r.raise_for_status()
            return r.json() if json else r
        except (requests.RequestException, ValueError):
            if i == tentativas - 1:
                raise
            time.sleep(min(3 * 2 ** i, 30))


def clear_cache() -> None:
    """Limpa a memória e força novo download (o dado em disco continua como reserva se a fonte falhar)."""
    global _refresh_em
    _refresh_em = time.time()
    with _lock:
        _cache.clear()


# --------------------------------------------------------------------------- fontes
def fetch_sgs(codigo: int, anos: int = 25) -> pd.DataFrame:
    url = f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{codigo}/dados"
    fim = date.today(); a = fim - timedelta(days=365 * anos)
    passo = timedelta(days=365 * 10 - 1) if codigo in SGS_DIARIAS else fim - a
    partes = []
    while a <= fim:
        b = min(a + passo, fim)
        dados = _http_get(url, {"formato": "json", "dataInicial": a.strftime("%d/%m/%Y"),
                                "dataFinal": b.strftime("%d/%m/%Y")}, tentativas=6, json=True)
        partes.append(pd.DataFrame(dados))
        a = b + timedelta(days=1)
    df = pd.concat(partes, ignore_index=True)
    df["data"] = pd.to_datetime(df["data"], dayfirst=True)
    df["valor"] = pd.to_numeric(df["valor"], errors="coerce")
    df = df.dropna().drop_duplicates("data").sort_values("data")
    if df.empty:
        raise ValueError(f"SGS {codigo} vazio")
    return df.assign(fonte=f"BCB/SGS {codigo}")[["data", "valor", "fonte"]]


def fetch_fred(serie: str) -> pd.DataFrame:
    """Usa a API oficial se FRED_API_KEY estiver definida (grátis, mais estável); senão o CSV público."""
    key = os.getenv("FRED_API_KEY")
    if key:
        r = _http_get("https://api.stlouisfed.org/fred/series/observations",
                      {"series_id": serie, "api_key": key, "file_type": "json"})
        df = pd.DataFrame(r.json()["observations"])[["date", "value"]]
    else:
        r = _http_get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={serie}", tentativas=1, timeout=30)
        df = pd.read_csv(io.StringIO(r.text))
    df.columns = ["data", "valor"]
    df["data"] = pd.to_datetime(df["data"])
    df["valor"] = pd.to_numeric(df["valor"], errors="coerce")
    df = df.dropna()
    if df.empty:
        raise ValueError(f"FRED {serie} vazio")
    return df.assign(fonte=f"FRED {serie}")


def fetch_pesos_ipca() -> pd.DataFrame:
    grupos = "7170,7445,7486,7558,7625,7660,7712,7766,7786"
    url = f"https://apisidra.ibge.gov.br/values/t/7060/n1/all/v/63,66/p/last%201/c315/{grupos}"
    r = _http_get(url)
    df = pd.DataFrame(r.json()[1:])[["D2C", "D4N", "D3N", "V"]]
    df.columns = ["var", "grupo", "mes", "v"]
    df["v"] = pd.to_numeric(df["v"], errors="coerce")
    df["grupo"] = df["grupo"].str.replace(r"^\d+\.", "", regex=True).str.strip()
    mes = df["mes"].iloc[0]
    out = df.pivot_table(index="grupo", columns="var", values="v").reset_index()
    out = out.rename(columns={"63": "variacao", "66": "peso"})[["grupo", "peso", "variacao"]]
    if out.empty or out.isna().any().any():
        raise ValueError("SIDRA incompleto")
    return out.assign(fonte=f"IBGE/SIDRA 7060 ({mes})")


SERIE_VAZIA = pd.DataFrame({"data": pd.to_datetime([]), "valor": pd.Series([], dtype=float), "fonte": pd.Series([], dtype=str)})


def get(key: str) -> pd.DataFrame:
    """key: nome em SGS/FRED ou 'sgs:<codigo>' para qualquer série do SGS."""
    def fetch():
        if key.startswith("sgs:"):
            return fetch_sgs(int(key[4:]))
        if key in SGS:
            return fetch_sgs(SGS[key])
        if key in FRED:
            return fetch_fred(FRED[key])
        raise KeyError(key)
    return cached(key, lambda: com_persistencia(key, fetch, SERIE_VAZIA))


# --------------------------------------------------------------------------- curva DI (B3)
def fetch_taxaswap(dia: date) -> pd.DataFrame:
    """Arquivo público TaxaSwap da B3 (pesquisapregao). Curva 'PRE' = DI x Pré, base 252.
    Layout (posições 1-based): 22-26 código da taxa, 42-46 dias corridos, 47-51 dias úteis,
    52 sinal, 53-66 taxa (7 decimais)."""
    r = _http_get(f"https://www.b3.com.br/pesquisapregao/download?filelist=TS{dia:%y%m%d}.ex_,",
                  tentativas=2, timeout=30)
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:          # zip externo
        inner = z.read(z.namelist()[0])
    with zipfile.ZipFile(io.BytesIO(inner)) as z:              # .ex_ autoextraível também é zip
        txt = z.read(z.namelist()[0]).decode("latin1")
    rows = []
    for l in txt.splitlines():
        if l[21:26].strip() == "PRE":
            taxa = int(l[52:66]) / 1e7 * (-1 if l[51] == "-" else 1)
            rows.append({"dias_corridos": int(l[41:46]), "dias_uteis": int(l[46:51]), "taxa": taxa})
    df = pd.DataFrame(rows)
    if df.empty:
        raise ValueError(f"TaxaSwap {dia} sem curva PRE")
    return df


def _curva_ate(alvo: date, max_volta: int = 10) -> tuple[date, pd.DataFrame]:
    """Procura o último pregão disponível em até `max_volta` dias antes de `alvo`."""
    erro = None
    for i in range(max_volta):
        d = alvo - timedelta(days=i)
        if d.weekday() >= 5:
            continue
        try:
            return d, fetch_taxaswap(d)
        except Exception as exc:  # noqa: BLE001  (feriado / arquivo ainda não publicado)
            erro = exc
    raise ValueError(f"Nenhuma curva B3 até {alvo}: {erro}")


def _fetch_curva_di() -> pd.DataFrame:
    d0, c0 = _curva_ate(date.today())
    alvos = {"1 mês atrás": d0 - timedelta(days=30), "1 ano atrás": d0 - timedelta(days=365)}
    partes = [c0.assign(curva=f"{d0:%d/%m/%Y}")]
    for nome, alvo in alvos.items():
        try:
            d, c = _curva_ate(alvo)
            partes.append(c.assign(curva=f"{nome} ({d:%d/%m/%Y})"))
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("Curva %s indisponível: %s", nome, exc)
    df = pd.concat(partes, ignore_index=True)
    df = df[df["dias_uteis"] <= 252 * 10]
    df["vertice_anos"] = (df["dias_uteis"] / 252).round(4)
    return df[["curva", "vertice_anos", "dias_uteis", "dias_corridos", "taxa"]].assign(fonte="B3 TaxaSwap (DI x Pré)")


def curva_di() -> pd.DataFrame:
    vazio = pd.DataFrame(columns=["curva", "vertice_anos", "dias_uteis", "dias_corridos", "taxa", "fonte"])
    return cached("curva_di", lambda: com_persistencia("curva_di", _fetch_curva_di, vazio))


VERTICES = {0.5: "6 meses", 1: "1 ano", 2: "2 anos", 3: "3 anos", 5: "5 anos", 10: "10 anos"}


def _interp_vertices(c: pd.DataFrame) -> dict[float, float]:
    anos = c["dias_uteis"].to_numpy() / 252
    tx = c["taxa"].to_numpy()
    ordem = np.argsort(anos)
    return {v: float(np.interp(v, anos[ordem], tx[ordem])) for v in VERTICES if anos.min() <= v <= anos.max()}


def _fetch_curva_hist(anos: int = 5) -> pd.DataFrame:
    """Histórico mensal da curva DI x Pré (último pregão de cada mês, arquivo TaxaSwap da B3),
    interpolada linearmente nos vértices de VERTICES. Incremental: só baixa os meses que faltam."""
    antigo = _carregar("curva_hist")
    feitos = set() if antigo is None else set(antigo["mes"])
    hoje = date.today()
    meses = pd.period_range(end=pd.Period(hoje, "M"), periods=12 * anos, freq="M")
    novos, erros = [], 0
    for m in meses:
        corrente = m == pd.Period(hoje, "M")
        if str(m) in feitos and not corrente:
            continue
        alvo = min(m.end_time.date(), hoje)
        try:
            d, c = _curva_ate(alvo)
            novos += [{"mes": str(m), "data": pd.Timestamp(d), "vertice": VERTICES[v], "taxa": t}
                      for v, t in _interp_vertices(c).items()]
        except Exception as exc:  # noqa: BLE001
            erros += 1
            LOGGER.warning("Curva B3 de %s indisponível: %s", m, exc)
    df = pd.DataFrame(novos)
    if antigo is not None:
        df = pd.concat([antigo[~antigo["mes"].isin(df["mes"].unique() if len(df) else [])], df], ignore_index=True)
    if df.empty:
        raise ValueError("Histórico da curva B3 vazio")
    return df.sort_values(["data", "vertice"]).reset_index(drop=True).assign(fonte="B3 TaxaSwap (DI x Pré)")


def curva_hist() -> dict[str, pd.DataFrame]:
    """{vértice: série mensal da taxa DI x Pré}."""
    vazio = pd.DataFrame(columns=["mes", "data", "vertice", "taxa", "fonte"])
    df = cached("curva_hist", lambda: com_persistencia("curva_hist", _fetch_curva_hist, vazio))
    return {nome: df[df["vertice"] == nome].rename(columns={"taxa": "valor"})[["data", "valor", "fonte"]]
            .reset_index(drop=True) for nome in VERTICES.values()}


TD_CSV = ("https://www.tesourotransparente.gov.br/ckan/dataset/df56aa42-484a-4a59-8184-7676580c81e3/"
          "resource/796d2059-14e9-44e3-80c9-2d9e30b405c1/download/PrecoTaxaTesouroDireto.csv")


def _fetch_tesouro() -> pd.DataFrame:
    """Taxas do Tesouro Direto (Tesouro Transparente). Para cada dia, interpola por prazo (anos até o vencimento)
    a taxa do Prefixado (LTN) e do IPCA+ (NTN-B Principal) em 2, 3 e 5 anos e calcula a inflação implícita
    (breakeven) = (1+pré)/(1+real) - 1. Formato longo: data, serie, valor."""
    r = _http_get(TD_CSV, tentativas=3, timeout=180)
    df = pd.read_csv(io.BytesIO(r.content), sep=";", decimal=",", encoding="latin1")
    df = df[df["Tipo Titulo"].isin(["Tesouro Prefixado", "Tesouro IPCA+"])]
    df["data"] = pd.to_datetime(df["Data Base"], dayfirst=True)
    df["venc"] = pd.to_datetime(df["Data Vencimento"], dayfirst=True)
    df = df[df["data"] >= pd.Timestamp.today() - pd.DateOffset(years=10)]
    df["prazo"] = (df["venc"] - df["data"]).dt.days / 365.25
    df = df[(df["prazo"] > 0.25) & df["Taxa Compra Manha"].gt(0)]
    linhas = []
    for (dia, tipo), g in df.groupby(["data", "Tipo Titulo"]):
        g = g.sort_values("prazo")
        x, y = g["prazo"].to_numpy(), g["Taxa Compra Manha"].to_numpy()
        for h in (2, 3, 5):
            if x.min() <= h <= x.max():  # sem extrapolar
                linhas.append({"data": dia, "tipo": tipo, "h": h, "taxa": float(np.interp(h, x, y))})
    t = pd.DataFrame(linhas).pivot_table(index=["data", "h"], columns="tipo", values="taxa").dropna().reset_index()
    t["implicita"] = ((1 + t["Tesouro Prefixado"] / 100) / (1 + t["Tesouro IPCA+"] / 100) - 1) * 100
    out = pd.concat([
        t.assign(serie=t["h"].map(lambda h: f"Prefixado {h} anos"), valor=t["Tesouro Prefixado"]),
        t.assign(serie=t["h"].map(lambda h: f"IPCA+ {h} anos"), valor=t["Tesouro IPCA+"]),
        t.assign(serie=t["h"].map(lambda h: f"Inflação implícita {h} anos"), valor=t["implicita"]),
    ])[["data", "serie", "valor"]]
    if out.empty:
        raise ValueError("Tesouro Direto sem Prefixado/IPCA+")
    return out.sort_values("data").reset_index(drop=True).assign(fonte="Tesouro Direto")


def tesouro() -> dict[str, pd.DataFrame]:
    vazio = pd.DataFrame(columns=["data", "serie", "valor", "fonte"])
    df = cached("tesouro", lambda: com_persistencia("tesouro", _fetch_tesouro, vazio))
    return {k: g[["data", "valor", "fonte"]].reset_index(drop=True) for k, g in df.groupby("serie")}


# --------------------------------------------------------------------------- Ipeadata (séries de terceiros: FGV, CNI, Fecomercio)
IPEA = {"nuci_fgv": "CE12_CUTIND12", "icei_cni": "CNI12_ICEIGER12", "icst_fgv": "FGV12_ICSTCA12",
        "icc_fecomercio": "FCESP12_IIC12"}
IPEA_FONTE = {"nuci_fgv": "FGV via Ipeadata", "icei_cni": "CNI via Ipeadata", "icst_fgv": "FGV via Ipeadata",
              "icc_fecomercio": "Fecomercio SP via Ipeadata"}


def fetch_ipea(codigo: str, fonte_nome: str) -> pd.DataFrame:
    dados = _http_get(f"http://www.ipeadata.gov.br/api/odata4/ValoresSerie(SERCODIGO='{codigo}')", timeout=60, json=True)
    df = pd.DataFrame(dados["value"])
    if df.empty:
        raise ValueError(f"Ipeadata {codigo} vazio")
    df["data"] = pd.to_datetime(df["VALDATA"].str[:10])
    df["valor"] = pd.to_numeric(df["VALVALOR"], errors="coerce")
    return df.dropna(subset=["valor"])[["data", "valor"]].sort_values("data").assign(fonte=f"{fonte_nome} ({codigo})")


def get_ipea(key: str) -> pd.DataFrame:
    return cached(f"ipea:{key}", lambda: com_persistencia(
        f"ipea:{key}", lambda: fetch_ipea(IPEA[key], IPEA_FONTE[key]), SERIE_VAZIA))


# --------------------------------------------------------------------------- IBGE/SIDRA — PIB trimestral e PMS
PIB_COMP = {"90707": "PIB", "93404": "Consumo das famílias", "93405": "Consumo do governo",
            "93406": "FBCF (investimento)", "93407": "Exportações", "93408": "Importações",
            "90687": "Agropecuária", "90691": "Indústria", "90696": "Serviços"}
PIB_VAR = {"6564": "t/t-1 (dessaz.)", "6561": "a/a"}


def _sidra(url: str) -> pd.DataFrame:
    dados = _http_get("https://apisidra.ibge.gov.br/values" + url, timeout=90, json=True)
    return pd.DataFrame(dados[1:])


def _fetch_pib_trimestral() -> pd.DataFrame:
    """SIDRA 5932: variação real do PIB e componentes (ótica da oferta e da demanda). Formato longo:
    data (1º dia do trimestre), componente, medida, valor."""
    df = _sidra(f"/t/5932/n1/all/v/{','.join(PIB_VAR)}/p/all/c11255/{','.join(PIB_COMP)}")
    df = df.rename(columns={"D2C": "var", "D3C": "per", "D4C": "comp", "V": "valor"})
    df["valor"] = pd.to_numeric(df["valor"], errors="coerce")
    df["data"] = pd.PeriodIndex.from_fields(year=df["per"].str[:4].astype(int),
                                            quarter=df["per"].str[4:].astype(int), freq="Q").to_timestamp()
    df["componente"] = df["comp"].map(PIB_COMP)
    df["medida"] = df["var"].map(PIB_VAR)
    out = df.dropna(subset=["valor"])[["data", "componente", "medida", "valor"]]
    if out.empty:
        raise ValueError("SIDRA 5932 vazio")
    return out.sort_values("data").reset_index(drop=True).assign(fonte="IBGE/SIDRA 5932")


def pib_trimestral() -> pd.DataFrame:
    vazio = pd.DataFrame(columns=["data", "componente", "medida", "valor", "fonte"])
    return cached("pib_trim", lambda: com_persistencia("pib_trim", _fetch_pib_trimestral, vazio))


def pib_serie(componente: str, medida: str) -> pd.DataFrame:
    df = pib_trimestral()
    return df[(df["componente"] == componente) & (df["medida"] == medida)][["data", "valor", "fonte"]].reset_index(drop=True)


def _fetch_pms() -> pd.DataFrame:
    """SIDRA 5906 (PMS): índice de volume de serviços, sem e com ajuste sazonal. Formato longo: data, serie, valor."""
    df = _sidra("/t/5906/n1/all/v/all/p/all/c11046/all")
    df = df[df["D4N"].str.contains("volume", case=False) & df["D2N"].str.contains("Número-índice", case=False)]
    df["serie"] = np.where(df["D2N"].str.contains("ajuste sazonal", case=False), "Volume (dessaz.)", "Volume")
    df["data"] = pd.to_datetime(df["D3C"], format="%Y%m")
    df["valor"] = pd.to_numeric(df["V"], errors="coerce")
    out = df.dropna(subset=["valor"])[["data", "serie", "valor"]]
    if out.empty:
        raise ValueError("SIDRA 5906 vazio")
    return out.sort_values("data").reset_index(drop=True).assign(fonte="IBGE/SIDRA 5906")


def pms() -> dict[str, pd.DataFrame]:
    vazio = pd.DataFrame(columns=["data", "serie", "valor", "fonte"])
    df = cached("pms", lambda: com_persistencia("pms", _fetch_pms, vazio))
    return {k: df[df["serie"] == k][["data", "valor", "fonte"]].reset_index(drop=True) for k in ("Volume", "Volume (dessaz.)")}


def get_pesos_ipca() -> pd.DataFrame:
    vazio = pd.DataFrame(columns=["grupo", "peso", "variacao", "fonte"])
    return cached("pesos_ipca", lambda: com_persistencia("pesos_ipca", fetch_pesos_ipca, vazio))


# --------------------------------------------------------------------------- Focus (BCB/Olinda)
FOCUS = "https://olinda.bcb.gov.br/olinda/servico/Expectativas/versao/v1/odata/"


def _focus(recurso: str, filtro: str, campos: str) -> pd.DataFrame:
    inicio = (date.today() - timedelta(days=365 * 6)).isoformat()
    # a API OData do BCB rejeita espaço codificado como "+" (padrão do requests): monta a URL com %20
    q = {"$filter": f"{filtro} and Data ge '{inicio}'", "$select": campos, "$format": "json", "$top": "100000"}
    url = FOCUS + recurso + "?" + "&".join(f"{k}={quote(v, safe=chr(39) + ',')}" for k, v in q.items())
    dados = _http_get(url, timeout=90, json=True)
    df = pd.DataFrame(dados["value"])
    if df.empty:
        raise ValueError(f"Focus {recurso} vazio")
    df["Data"] = pd.to_datetime(df["Data"])
    return df


def _fetch_focus_ipca() -> pd.DataFrame:
    """Mediana do Focus para o IPCA: ano corrente, +1, +2 (curva anual) e 12 meses à frente (suavizada).
    Formato longo: data, horizonte, valor."""
    an = _focus("ExpectativasMercadoAnuais", "Indicador eq 'IPCA' and baseCalculo eq 0", "Data,DataReferencia,Mediana")
    an["k"] = an["DataReferencia"].astype(int) - an["Data"].dt.year  # 0 = ano corrente, 1 = ano seguinte...
    an = an[an["k"].between(0, 2)]
    an["horizonte"] = an["k"].map({0: "Ano corrente", 1: "Ano seguinte", 2: "Dois anos à frente"})
    m12 = _focus("ExpectativasMercadoInflacao12Meses", "Indicador eq 'IPCA' and Suavizada eq 'S' and baseCalculo eq 0",
                 "Data,Mediana").assign(horizonte="12 meses à frente")
    df = pd.concat([an[["Data", "horizonte", "Mediana"]], m12[["Data", "horizonte", "Mediana"]]], ignore_index=True)
    df.columns = ["data", "horizonte", "valor"]
    return df.sort_values("data").drop_duplicates(["data", "horizonte"]).assign(fonte="BCB/Focus")


def focus_ipca() -> dict[str, pd.DataFrame]:
    vazio = pd.DataFrame(columns=["data", "horizonte", "valor", "fonte"])
    df = cached("focus_ipca", lambda: com_persistencia("focus_ipca", _fetch_focus_ipca, vazio))
    ordem = ["Ano corrente", "Ano seguinte", "Dois anos à frente", "12 meses à frente"]
    return {h: df[df["horizonte"] == h][["data", "valor", "fonte"]].reset_index(drop=True) for h in ordem}


def media_series(dfs: list[pd.DataFrame], fonte_nome: str) -> pd.DataFrame:
    """Média simples, mês a mês, de séries com mesma frequência (só meses em que todas existem)."""
    dfs = [d for d in dfs if len(d)]
    if not dfs:
        return _out(pd.Series(dtype=float, index=pd.DatetimeIndex([])), INDISPONIVEL)
    m = pd.concat([d.set_index("data")["valor"] for d in dfs], axis=1).dropna().mean(axis=1)
    return _out(m, fonte_nome)


# --------------------------------------------------------------------------- transformações
def _out(s: pd.Series, fonte: str) -> pd.DataFrame:
    s = s.replace([np.inf, -np.inf], np.nan).dropna()
    return pd.DataFrame({"data": s.index, "valor": s.values, "fonte": fonte})


def acum_12m(df):
    s = df.set_index("data")["valor"]
    return _out(((1 + s / 100).rolling(12).apply(np.prod, raw=True) - 1) * 100, fonte(df))


def yoy(df):
    s = df.set_index("data")["valor"].resample("MS").last()
    return _out(s.pct_change(12, fill_method=None) * 100, fonte(df))


def mensal(df):
    return _out(df.set_index("data")["valor"].resample("MS").mean(), fonte(df))


def soma_12m(df):
    return _out(df.set_index("data")["valor"].rolling(12).sum(), fonte(df))


def diff(df):
    return _out(df.set_index("data")["valor"].diff(), fonte(df))


def media_movel(df, n=12):
    return _out(df.set_index("data")["valor"].rolling(n).mean(), fonte(df))


def vol_realizada(df, janela):
    s = df.set_index("data")["valor"]
    return _out(np.log(s).diff().rolling(janela).std() * np.sqrt(252) * 100, fonte(df))
