# Painel Macroeconômico — Brasil & EUA

FastAPI (backend/ETL) + HTML/JS com Plotly (frontend). Mesmo modelo de deploy do Quant Risk Engine (Docker no Render).

## Rodar localmente
```powershell
.\.venv\Scripts\python.exe -m uvicorn api_app:app --reload --port 7860
# abrir http://localhost:7860
```

## Estrutura
| Arquivo | Papel |
|---|---|
| `macro_data.py` | ETL (BCB/SGS, IBGE/SIDRA, FRED), cache em memória de 6h + último dado real salvo em `data_cache/`, transformações |
| `api_app.py` | Rotas: `/` (página), `/api/aba/{inflacao,juros,atividade,fiscal,credito,externo,eua}`, `/api/refresh`, `/health` |
| `static/` | `index.html`, `app.js` (gráficos, filtro de período, download CSV), `style.css` |

## Fontes
- **BCB/SGS**: IPCA, IPCA-15, IGP-M, Selic, IBC-Br, PIB, PNAD, CAGED (estoque → saldo por diferença), PIM, PMC, PTAX, balança, reservas.
- **IBGE/SIDRA 7060**: pesos e variação dos 9 grupos do IPCA.
- **FRED**: CPI, PCE, Fed Funds, Payroll, Brent, minério, soja. Defina `FRED_API_KEY`
  (grátis em https://fred.stlouisfed.org/docs/api/api_key.html) para usar a API oficial; sem ela usa o CSV público, que costuma ser lento/instável.
- **Aberturas do IPCA (SGS)**: grupos (1635–1643), serviços/industriais/alimentação no domicílio (10844, 27863, 27864),
  núcleos (4466, 11426, 16122, 28750, 11427, 16121, 27839, 28751), outras classificações (11428, 4449, 4447, 4448, 10843, 10842, 10841),
  difusão (21379) e IPCA 12m oficial (13522). Acumulado 12m calculado a partir do m/m.
- **BCB/SGS (adicionais)**: INPC (188), IGP-DI (190), IPA-M/IPC-M/INCC-M (7450/7453/7456), CDI (4389), TJLP (256).
- **Focus (BCB/Olinda)**: mediana do IPCA para ano corrente, +1, +2 e 12 meses à frente (suavizada).
- **Tesouro Direto** (Tesouro Transparente, `PrecoTaxaTesouroDireto.csv`): Prefixado e IPCA+ interpolados em 3 e 5 anos → juro real e inflação implícita.
- **IBGE/SIDRA 5932**: PIB real trimestral e componentes (demanda e oferta), t/t-1 dessazonalizado e a/a. **SIDRA 5906**: volume de serviços (PMS).
- **Ipeadata**: NUCI da indústria (FGV), ICEI (CNI), confiança da construção (FGV) e do consumidor (Fecomercio SP).
- **Fiscal (BCB/SGS)**: NFSP do setor público consolidado em 12 meses, % PIB — nominal (5727), primário (5793), juros (5760), exibidas com sinal invertido (positivo = superávit); DBGG (13762) e DLSP (4513).
- **Crédito (BCB/SGS)**: saldos PF/PJ (20541/20540) e livres/direcionados (20542/20593), crédito/PIB (20622), concessões (20631), juros médios (20714–20717), spread (20783), inadimplência total/PJ/PF (21082–21084).
- **Setor externo (BCB/SGS)**: transações correntes e IDP em 12 meses, % PIB (23079/23080), transações correntes mensais em US$ mi (22701), câmbio real efetivo IPCA (11752).
- **EUA (FRED)**: desemprego U-3/U-6, participação, emprego/população, salário/hora (BLS); PIB real % t/t anualizado e contribuições de consumo, investimento, governo e exportações líquidas (BEA).
- **Histórico da curva DI**: último pregão de cada mês (5 anos) do TaxaSwap da B3, vértices 6m–10a; baixado de forma incremental.
- **Curva DI x Pré**: arquivo público TaxaSwap da B3 (`b3.com.br/pesquisapregao/download?filelist=TSaammdd.ex_,`) — último pregão, ~1 mês e ~1 ano antes. Se a B3 falhar, usa a última curva salva.

Localmente a chave do FRED fica em `.env` (`FRED_API_KEY=...`), que está no `.gitignore` — nunca comite esse arquivo.

**Não há dados simulados.** Se uma fonte falha, o painel mantém o último dado real baixado (em `data_cache/`) e tenta de novo em 10 min. Sem nenhum download anterior, a série aparece como “Indisponível”.

## Prévia estática
`.venv\Scripts\python.exe tools\snapshot.py` gera `dist/preview.html`: um único HTML com os dados embutidos, para ver o painel fora do computador local.

## Deploy no Render
1. Suba esta pasta para um repositório no GitHub (o `.venv` está no `.gitignore`).
2. Render → **New → Blueprint** → selecione o repositório (lê o `render.yaml`).
3. Em **Environment**, adicione `FRED_API_KEY`.
4. Plano free hiberna após inatividade: o 1º acesso demora ~1 min (boot + download das séries).
