import json
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

TZ_SP = timezone(timedelta(hours=-3))
HEADERS = {"User-Agent": "Mozilla/5.0 MonitoramentoJP/2.0"}


def _parse_val(s: str) -> float:
    try:
        return float(str(s or "0").replace(".", "").replace(",", "."))
    except Exception:
        return 0.0


def _fmt_brl(val: float) -> str:
    s = f"{val:,.2f}"
    return "R$ " + s.replace(",", "X").replace(".", ",").replace("X", ".")


def _parse_dt_br(s: str) -> Optional[datetime]:
    try:
        return datetime.strptime(str(s).strip(), "%d/%m/%Y").replace(tzinfo=TZ_SP)
    except Exception:
        return None


def _fmt_data_dias(d: datetime) -> str:
    """Ex.: 28/10/2026 (há 46 dias) — com aviso se caiu em sábado/domingo."""
    dias = (datetime.now(TZ_SP).date() - d.date()).days
    txt = f"{d:%d/%m/%Y} (há {dias} dia{'s' if dias != 1 else ''})" if dias > 0 else f"{d:%d/%m/%Y} (hoje)"
    if d.weekday() >= 5:
        txt += " ⚠️ FIM DE SEMANA"
    return txt


def fetch_latest_tcesp_despesas(municipio_slug: str = "junqueiropolis", max_months_back: int = 4) -> Optional[Dict[str, Any]]:
    """
    Consulta a API oficial e gratuita do Tribunal de Contas do Estado de São Paulo (TCE-SP)
    para encontrar o mês mais recente com despesas publicadas da Prefeitura.
    """
    agora = datetime.now(TZ_SP)
    year, month = agora.year, agora.month

    for _ in range(max_months_back):
        url = f"https://transparencia.tce.sp.gov.br/api/json/despesas/{municipio_slug}/{year}/{month}"
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=25) as r:
                raw = r.read().decode("utf-8", errors="ignore")
            data = json.loads(raw) if raw.strip().startswith("[") else []
            if data:
                return {
                    "ano": year,
                    "mes": month,
                    "api_url": url,
                    "portal_url": f"https://transparencia.tce.sp.gov.br/municipio/{municipio_slug}",
                    "rows": data,
                }
        except Exception as e:
            print(f"[tcesp] Erro {year}/{month}: {e}")

        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return None


def summarize_prefeitura_gastos(
    municipio_slug: str = "junqueiropolis",
    orgao_filter: str = "PREFEITURA",
    fornecedor_query: str = "",
) -> Optional[Dict[str, Any]]:
    """
    Agrega os gastos reais da Prefeitura no mês oficial mais recente do TCE-SP:
    total pago, total empenhado, top 5 fornecedores e maiores pagamentos individuais.
    """
    pack = fetch_latest_tcesp_despesas(municipio_slug)
    if not pack:
        return None

    rows = pack["rows"]
    pagos_by_forn: Dict[str, float] = {}
    emp_by_forn: Dict[str, float] = {}
    total_pago = 0.0
    total_empenhado = 0.0
    pagamentos_lista: List[Tuple[float, str, str, str]] = []
    mes_nome = ""

    fq = fornecedor_query.strip().lower()
    datas_by_forn: Dict[str, List[datetime]] = {}
    todas_datas: List[datetime] = []

    for r in rows:
        orgao = str(r.get("orgao") or "").upper()
        if orgao_filter and orgao_filter.upper() not in orgao:
            continue
        forn = str(r.get("nm_fornecedor") or "Não informado").strip()
        if fq and fq not in forn.lower():
            continue
        if not mes_nome:
            mes_nome = str(r.get("mes") or f"{pack['mes']:02d}").strip()
        evento = str(r.get("evento") or "").strip().lower()
        val = _parse_val(r.get("vl_despesa", "0"))
        dt = str(r.get("dt_emissao_despesa") or "").strip()
        emp = str(r.get("nr_empenho") or "").strip()

        if "pago" in evento:
            total_pago += val
            pagos_by_forn[forn] = pagos_by_forn.get(forn, 0.0) + val
            pagamentos_lista.append((val, forn, dt, emp))
            d_obj = _parse_dt_br(dt)
            if d_obj:
                datas_by_forn.setdefault(forn, []).append(d_obj)
                todas_datas.append(d_obj)
        elif "empenh" in evento:
            total_empenhado += val
            emp_by_forn[forn] = emp_by_forn.get(forn, 0.0) + val

    # Se não houver evento "Pago", usa "Empenhado" como fallback para top fornecedores
    base_forn = pagos_by_forn if pagos_by_forn else emp_by_forn
    top_forn = sorted(base_forn.items(), key=lambda x: x[1], reverse=True)[:5]
    pagamentos_lista.sort(key=lambda x: x[0], reverse=True)

    return {
        "ano": pack["ano"],
        "mes": pack["mes"],
        "mes_nome": mes_nome or f"{pack['mes']:02d}",
        "api_url": pack["api_url"],
        "portal_url": pack["portal_url"],
        "total_pago": total_pago,
        "total_empenhado": total_empenhado,
        "total_pago_fmt": _fmt_brl(total_pago),
        "total_empenhado_fmt": _fmt_brl(total_empenhado),
        "top_fornecedores": [(nm, _fmt_brl(v)) for nm, v in top_forn],
        "top_fornecedores_detalhe": [
            {
                "nome": nm,
                "valor_fmt": _fmt_brl(v),
                "qtd": len(datas_by_forn.get(nm, [])),
                "primeiro": _fmt_data_dias(min(datas_by_forn[nm])) if datas_by_forn.get(nm) else "",
                "ultimo": _fmt_data_dias(max(datas_by_forn[nm])) if datas_by_forn.get(nm) else "",
            }
            for nm, v in top_forn
        ],
        "periodo_pagamentos": (
            f"{min(todas_datas):%d/%m/%Y} a {max(todas_datas):%d/%m/%Y}" if todas_datas else ""
        ),
        "maiores_pagamentos": [
            {"valor_fmt": _fmt_brl(v), "fornecedor": f, "data": d, "empenho": e,
             "data_dias": _fmt_data_dias(_parse_dt_br(d)) if _parse_dt_br(d) else d}
            for v, f, d, e in pagamentos_lista[:4]
        ],
    }
