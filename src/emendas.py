"""Dinheiro federal para Junqueiropolis (Portal da Transparencia, API oficial; chave no secret TRANSPARENCIA_KEY).

Fase 1: so COLETA e REGISTRA em state/emendas.json (dados publicos) para conferirmos o formato real.
Os avisos no grupo so serao ligados depois dessa conferencia.
"""
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

API = "https://api.portaldatransparencia.gov.br/api-de-dados"
IBGE = {"junqueiropolis": "3526001", "dracena": "3514403"}


def _get(caminho: str, params: Dict[str, Any], chave: str) -> Any:
    url = f"{API}/{caminho}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"chave-api-dados": chave, "Accept": "application/json",
                                               "User-Agent": "MonitoramentoJP/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def coletar(path_saida: str, agora: datetime, cidade: str = "junqueiropolis") -> Dict[str, Any]:
    chave = (os.environ.get("TRANSPARENCIA_KEY") or "").strip()
    try:
        banco = json.load(open(path_saida, encoding="utf-8"))
    except Exception:
        banco = {}
    if not chave:
        return banco
    ult = banco.get("ultima_coleta", "")
    if ult and (agora.replace(tzinfo=None) - datetime.fromisoformat(ult)).total_seconds() < 6 * 3600:
        return banco  # a cada 6 h (a API tem limite de consultas)
    ibge = IBGE[cidade]
    erros: List[str] = []
    transf: List[Any] = []
    for k in range(3):  # mes atual e 2 anteriores
        mes = (agora.replace(day=1) - timedelta(days=28 * k)).strftime("%Y%m")
        for pagina in range(1, 11):
            try:
                lote = _get("despesas/transferencias", {"mesAno": mes, "codigoIbge": ibge, "pagina": pagina}, chave)
            except Exception as e:
                erros.append(f"transferencias {mes} p{pagina}: {str(e)[:150]}")
                break
            if not lote:
                break
            transf += lote
    conv: List[Any] = []
    for pagina in range(1, 6):
        try:
            lote = _get("convenios", {"codigoIBGE": ibge, "dataInicial": f"01/01/{agora.year - 1}",
                                      "dataFinal": agora.strftime("%d/%m/%Y"), "pagina": pagina}, chave)
        except Exception as e:
            erros.append(f"convenios p{pagina}: {str(e)[:150]}")
            break
        if not lote:
            break
        conv += lote
    tipos: Any = banco.get("tipos_transferencia")
    if not tipos:
        try:
            tipos = _get("despesas/tipo-transferencia", {}, chave)
        except Exception as e:
            erros.append(f"tipos: {str(e)[:150]}")
    banco.update({"ultima_coleta": agora.replace(tzinfo=None).isoformat(timespec="seconds"), "cidade": cidade,
                  "ibge": ibge, "transferencias": transf[:400], "convenios": conv[:200], "tipos_transferencia": tipos,
                  "erros": erros, "n_transferencias": len(transf), "n_convenios": len(conv)})
    with open(path_saida, "w", encoding="utf-8") as f:
        json.dump(banco, f, ensure_ascii=False, indent=1)
    print(f"[emendas] {len(transf)} transferencias, {len(conv)} convenios, {len(erros)} erro(s)")
    return banco


# ---------------------------------------------------------------- fase 2: avisos no grupo (Junqueiropolis)
def _num(v: Any) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(".", "").replace(",", "."))
    except Exception:
        return 0.0


def _brl(v: float) -> str:
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _d(x: Any) -> str:
    return (x or {}).get("descricao") or (x or {}).get("nome") or "" if isinstance(x, dict) else str(x or "")


def _data_br(iso: str) -> str:
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}" if iso and len(iso) >= 10 else ""


PORTAL = "https://portaldatransparencia.gov.br/localidades/3526001-junqueiropolis"


def gerar_cards(banco: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Dinheiro federal NOVO para Junqueiropolis vira card: repasses do mes (agrupados), convenio novo e parcela
    liberada. 1a vez: so registra o que ja existe (nada antigo)."""
    vistos = state.setdefault("federal_vistos", [])
    primeira = not vistos
    vs = set(vistos)
    items: List[Dict[str, Any]] = []
    # 1) repasses (transferencias) novos, agrupados por mes
    novos: Dict[str, List[Dict[str, Any]]] = {}
    for t in banco.get("transferencias", []):
        k = f"tf:{t.get('id')}"
        if k in vs:
            continue
        vs.add(k)
        vistos.append(k)
        novos.setdefault(str(t.get("mesAno")), []).append(t)
    if not primeira:
        for mes, lista in sorted(novos.items()):
            total = sum(_num(t.get("valor")) for t in lista)
            linhas = []
            for t in sorted(lista, key=lambda x: -_num(x.get("valor")))[:10]:
                auto = "repasse automático" if "Constitucionais" in str(t.get("tipoTransferencia")) else "repasse federal"
                acao = _d(t.get("acao")).capitalize()[:120] or _d(t.get("programa")).capitalize()[:120]
                linhas.append(f"• {_brl(_num(t.get('valor')))} — {acao} ({_d(t.get('orgao'))[:60]}; {auto}; "
                              f"para: {_d(t.get('favorecido'))[:50]})")
            if len(lista) > 10:
                linhas.append(f"• … e mais {len(lista) - 10} repasses")
            items.append({
                "id": "fed_" + mes + "_" + str(len(lista)) + "_" + str(int(total)),
                "priority": 2,
                "etiqueta": "💸 DINHEIRO FEDERAL — JUNQUEIRÓPOLIS",
                "tag_header": "🟢 [JUNQUEIRÓPOLIS] 💸 DINHEIRO FEDERAL NOVO (Portal da Transparência)",
                "titulo": f"{len(lista)} repasse(s) federal(is) novo(s) para Junqueirópolis — {mes[4:]}/{mes[:4]}: {_brl(total)}",
                "resumo": "💰 O que entrou:\n" + "\n".join(linhas)
                          + "\n\nℹ️ 'Repasse automático' = previsto em lei (FPM, royalties etc.). Os outros vêm de "
                            "programas federais (saúde, educação, assistência).",
                "fonte": "Portal da Transparência do Governo Federal (API oficial)",
                "link": PORTAL,
                "data_dado": f"{mes[4:]}/{mes[:4]}",
            })
    # 2) convenios: novo ou com parcela liberada nova
    for c in banco.get("convenios", []):
        ult = c.get("dataUltimaLiberacao") or ""
        k = f"cv:{c.get('id')}:{ult}:{c.get('valorLiberado')}"
        if k in vs:
            continue
        vs.add(k)
        vistos.append(k)
        if primeira or c.get("situacao") in ("CONVÊNIO ANULADO", "EXCLUÍDO", "ARQUIVADO"):
            continue
        dim = c.get("dimConvenio") or {}
        org = (c.get("orgao") or {}).get("nome", "")
        ja_tinha = any(str(x).startswith(f"cv:{c.get('id')}:") for x in vistos[:-1])
        tipo = "PARCELA LIBERADA" if ja_tinha else "CONVÊNIO"
        items.append({
            "id": "cv_" + str(c.get("id")) + "_" + ult,
            "priority": 2,
            "etiqueta": f"🏗️ {tipo} FEDERAL — JUNQUEIRÓPOLIS",
            "tag_header": f"🟢 [JUNQUEIRÓPOLIS] 🏗️ {tipo} FEDERAL (Portal da Transparência)",
            "titulo": f"{dim.get('objeto', 'Convênio')[:150]} — {_brl(_num(c.get('valor')))}",
            "resumo": (f"📄 Convênio nº {dim.get('numero', '')} com {org}\n"
                       f"💰 Valor total: {_brl(_num(c.get('valor')))} · já liberado: {_brl(_num(c.get('valorLiberado')))}"
                       f" · contrapartida da Prefeitura: {_brl(_num(c.get('valorContrapartida')))}\n"
                       f"📅 Última liberação: {_data_br(ult) or 'ainda não liberado'}"
                       f" ({_brl(_num(c.get('valorDaUltimaLiberacao')))}) · vigência até {_data_br(c.get('dataFinalVigencia') or '')}\n"
                       f"📌 Situação: {c.get('situacao', '')}"),
            "fonte": "Portal da Transparência do Governo Federal (API oficial)",
            "link": PORTAL,
            "data_dado": _data_br(ult) or _data_br(c.get("dataPublicacao") or ""),
        })
    state["federal_vistos"] = vistos[-3000:]
    if primeira:
        print(f"[emendas] 1a vez: {len(vs)} registros guardados (sem cards)")
    return items


# ---------------------------------------------------------------- empresa punida (CEIS / CNEP)
def empresa_punida(nome: str) -> Optional[List[str]]:
    """Consulta as listas oficiais de empresas punidas. None = nao deu para consultar; [] = nao consta."""
    import re
    import unicodedata
    chave = (os.environ.get("TRANSPARENCIA_KEY") or "").strip()
    if not chave or not nome:
        return None

    def base(t: str) -> str:
        t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().upper()
        t = re.sub(r"\(.*?\)|[^A-Z0-9 ]", " ", t)
        t = re.sub(r"\b(LTDA|EPP|ME|EIRELI|S A|SA)\b", " ", t)
        return re.sub(r"\s+", " ", t).strip()

    alvo = base(nome)
    achados: List[str] = []
    try:
        for cad in ("ceis", "cnep"):
            for r in _get(cad, {"nomeSancionado": alvo[:60], "pagina": 1}, chave) or []:
                sanc = (r.get("sancionado") or {})
                nome_r = sanc.get("nome") or (r.get("pessoa") or {}).get("nome") or ""
                if base(nome_r) != alvo:
                    continue  # so nome IDENTICO (evita confundir empresas parecidas)
                tipo = (r.get("tipoSancao") or {}).get("descricaoResumida") or "sanção"
                org = (r.get("orgaoSancionador") or {}).get("nome", "")
                ate = r.get("dataFimSancao") or "sem data de fim"
                achados.append(f"{cad.upper()}: {tipo} — {org} (até {ate})")
    except Exception as e:
        print(f"[ceis] {e}")
        return None
    return achados
