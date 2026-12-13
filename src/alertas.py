"""Alertas "PARA INVESTIGAR" — padroes fora do comum em dados OFICIAIS. Nunca acusacao: so "vale olhar".

Regras:
 1. Viagem cara: custo por dia bem acima da mediana das viagens oficiais da Camara.
 2. Contrato prorrogado varias vezes: mesmo contrato prorrogado em mais de uma edicao do Diario Oficial.
 3. Muitos pagamentos pequenos para a mesma empresa no mesmo mes (TCE-SP), fora pagamentos de rotina.
 4. Fornecedor que nao aparecia entre os grandes e de repente recebe valor alto (TCE-SP).
"""
import hashlib
import re
import statistics
from datetime import datetime
from typing import Any, Dict, List

TCE_PORTAL = "https://transparencia.tce.sp.gov.br/municipio/junqueiropolis"
VIAGENS_PORTAL = "https://www.cmjunqueiropolis.sp.gov.br/portal/relatorio-viagens"
ROTINA = re.compile(
    r"FOLHA|INSS|I N S S|PREVID|ELEKTRO|ENERGIA|SABESP|BANCO|CAIXA|RECEITA|FGTS|PASEP|TRIBUNAL|JUIZO|JUÍZO|"
    r"SANTA CASA|IRMANDADE|CONSORCIO|CONSÓRCIO|TELEFONICA|TELEFÔNICA|CORREIOS|DETRAN|MUNICIPIO|MUNICÍPIO|"
    r"SINDICATO|PREFEITURA|INSTITUTO DE PREVID", re.I)


def _n(t: str) -> str:
    import unicodedata
    return re.sub(r"[^a-z0-9 ]", "", unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower())


def _brl(v: float) -> str:
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _id(regra: str, chave: str) -> str:
    return "alr_" + hashlib.sha1(f"{regra}:{chave}".encode()).hexdigest()[:12]


def _card(regra: str, chave: str, titulo: str, fatos: List[str], porque: str, conferir: str, link: str,
          data: str) -> Dict[str, Any]:
    return {
        "id": _id(regra, chave),
        "priority": 3,
        "etiqueta": "🔍 PARA INVESTIGAR — JUNQUEIRÓPOLIS",
        "tag_header": "🟢 [JUNQUEIRÓPOLIS] 🔍 PARA INVESTIGAR (não é acusação)",
        "titulo": titulo,
        "resumo": "\n".join(
            ["📊 O que os dados oficiais mostram:"] + [f"• {f}" for f in fatos]
            + [f"❓ Por que chamou atenção: {porque}", f"🔎 Como conferir: {conferir}",
               "⚠️ Isso NÃO prova irregularidade: é só um padrão fora do comum que vale apurar."]),
        "fonte": "Dados oficiais (TCE-SP / Câmara / Diário Oficial) — análise automática",
        "link": link,
        "data_dado": data,
        "aviso": "Alerta automático para apuração jornalística. Não publicar como acusação.",
    }


def _viagens_caras(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    viagens = []
    for url, d in (state.get("viagens_cache") or {}).items():
        try:
            ida = datetime.strptime(d.get("ida", ""), "%d/%m/%Y")
            volta = datetime.strptime(d.get("volta") or d["ida"], "%d/%m/%Y")
        except Exception:
            continue
        dias = (volta.date() - ida.date()).days + 1
        if d.get("utilizado", 0) > 0 and dias > 0:
            viagens.append((d["utilizado"] / dias, dias, d, url))
    if len(viagens) < 4:
        return []
    mediana = statistics.median(v[0] for v in viagens)
    out = []
    for por_dia, dias, d, url in viagens:
        if por_dia >= 1.6 * mediana and por_dia >= 400:
            quem = ", ".join(d.get("integrantes") or []) or "vereador(es) no relatório"
            out.append(_card(
                "viagem", url, f"Viagem com custo por dia acima do padrão — {quem}",
                [f"Quem foi: {quem}", f"Período: {d['ida']} a {d.get('volta') or d['ida']} ({dias} dia{'s' if dias > 1 else ''})",
                 f"Gastou {_brl(d['utilizado'])} ≈ {_brl(por_dia)} por dia",
                 f"Padrão (mediana) das {len(viagens)} viagens oficiais: {_brl(mediana)} por dia"],
                f"o custo por dia é {por_dia / mediana:.1f} vezes o padrão das outras viagens da Câmara.",
                "abra o relatório e o PDF da viagem e veja hospedagem, transporte e alimentação.",
                url, d.get("volta") or d["ida"]))
    return out


def _contratos_prorrogados(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    banco = state.setdefault("contratos_prorrogados", {})
    for it in state.get("queue", {}).values():
        if not str(it.get("id", "")).startswith("do_"):
            continue
        linhas = str(it.get("resumo", "")).splitlines()
        for k, ln in enumerate(linhas):
            m = re.search(r"•\s*(R\$\s*[\d\.]+,\d{2})\s*—\s*para:.*?prorrogar o contrato n[º°]\s*([\d/\.]+)", ln)
            if not m:
                continue
            emp = ""
            if k + 1 < len(linhas) and "🏢" in linhas[k + 1]:
                emp = re.sub(r"\s*\|.*$", "", linhas[k + 1].split("🏢", 1)[1]).strip()
            reg = banco.setdefault(m.group(2), [])
            edicao = it.get("id")
            if all(r["edicao"] != edicao for r in reg):
                reg.append({"edicao": edicao, "valor": m.group(1), "empresa": emp, "data": it.get("data_dado", "")[:10],
                            "link": it.get("pdf") or it.get("link", "")})
    out = []
    for contrato, reg in banco.items():
        if len(reg) >= 2:
            emp = next((r["empresa"] for r in reg if r["empresa"]), "empresa no Diário")
            out.append(_card(
                "prorrog", f"{contrato}:{len(reg)}", f"Contrato nº {contrato} prorrogado {len(reg)} vezes — {emp}",
                [f"{r['data']}: prorrogação no valor de {r['valor']}" for r in reg] + [f"Empresa: {emp}"],
                "o mesmo contrato voltou a ser prorrogado em edições diferentes do Diário Oficial.",
                "compare as edições no PDF oficial e verifique se houve nova licitação ou só aditivos.",
                reg[-1]["link"], reg[-1]["data"]))
    return out


def _tce(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    hist = state.get("tce_hist") or {}
    meses = sorted(k for k, v in hist.items() if v.get("linhas") and "fornecedores" in v)
    out = []
    for i, mes in enumerate(meses[-3:]):  # so os ultimos 3 meses publicados
        idx = meses.index(mes)
        forn = hist[mes]["fornecedores"]
        mes_txt = f"{mes[5:]}/{mes[:4]}"
        anteriores = set()
        for m_ant in meses[max(0, idx - 6):idx]:
            anteriores |= set(hist[m_ant]["fornecedores"])
        for nome, (total, qtd, pequenos) in forn.items():
            if ROTINA.search(nome):
                continue
            janela = meses[max(0, idx - 6):idx]
            hist_qtd = [hist[m]["fornecedores"][nome][1] for m in janela if nome in hist[m]["fornecedores"]]
            media_qtd = (sum(hist_qtd) / len(hist_qtd)) if hist_qtd else 0
            com_contrato = any(_n(nome)[:18] in _n(r.get("empresa", ""))
                               for regs in (state.get("contratos_prorrogados") or {}).values() for r in regs)
            pico = len(janela) >= 3 and qtd >= max(12, 2.5 * media_qtd)
            antes_txt = (f"Nos 6 meses anteriores, recebeu R$ 20 mil+ em {len(hist_qtd)} deles, com média de "
                         f"{media_qtd:.0f} pagamentos nesses meses") if hist_qtd else \
                "Nos 6 meses anteriores, não recebeu R$ 20 mil ou mais em nenhum mês"
            if pico and pequenos >= 10 and total >= 40000 and not com_contrato:
                out.append(_card(
                    "fracion", f"{mes}:{nome}", f"Muitos pagamentos pequenos para {nome} em {mes_txt}",
                    [f"Empresa: {nome}", f"{qtd} pagamentos no mês, {pequenos} deles de até R$ 8 mil",
                     f"Total pago no mês: {_brl(total)}",
                     antes_txt],
                    "muitos pagamentos pequenos para a mesma empresa podem indicar compra dividida "
                    "(o que às vezes evita licitação) — ou só compras de rotina.",
                    "veja no portal do TCE os empenhos dessa empresa no mês e se há contrato ou licitação.",
                    TCE_PORTAL, f"{mes_txt}"))
            if total >= 100000 and nome not in anteriores and len(meses[max(0, idx - 6):idx]) >= 3:
                out.append(_card(
                    "novo", f"{mes}:{nome}", f"Fornecedor novo entre os grandes: {nome} ({mes_txt})",
                    [f"Empresa: {nome}", f"Recebeu {_brl(total)} em {mes_txt} ({qtd} pagamento{'s' if qtd != 1 else ''})",
                     "Não aparecia entre os fornecedores com R$ 20 mil+ nos 6 meses anteriores"],
                    "um fornecedor que não aparecia entre os grandes passou a receber valor alto de uma vez.",
                    "procure a licitação ou contrato dessa empresa no PNCP e no Diário Oficial.",
                    TCE_PORTAL, f"{mes_txt}"))
    return out


def gerar_alertas(cfg: Dict[str, Any], state: Dict[str, Any], maximo: int = 3) -> List[Dict[str, Any]]:
    """Cards de alerta novos (no maximo `maximo` por ciclo, para nao inundar o grupo)."""
    vistos = set(state.get("seen_ids", []))
    todos: List[Dict[str, Any]] = []
    for regra in (_viagens_caras, _contratos_prorrogados, _tce):
        try:
            todos += regra(state)
        except Exception as e:
            print(f"[alertas] {regra.__name__}: {e}")
    novos = [a for a in todos if a["id"] not in vistos]
    if novos:
        print(f"[alertas] {len(novos)} alerta(s) para investigar (enviando ate {maximo})")
    return novos[:maximo]
