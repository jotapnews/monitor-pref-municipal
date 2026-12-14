"""🕵️ Sherlock / 🔍 Watson / 🗣️ Fofoqueiro investigando os VEREADORES de Junqueiropolis (Monitoramento JP).

So dado oficial que o bot ja tem: viagens da Camara (relatorio oficial), pagamentos no nome (TCE-SP) e
proposicoes da Camara (dados abertos). Nunca acusa: mostra o numero, compara com o padrao e explica.
"""
import re
import statistics
import time
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Dict, List

SHERLOCK, WATSON, FOFO = "🕵️ <b>Sherlock</b>", "🔍 <b>Watson</b>", "🗣️ <b>Fofoqueiro</b>"


def _n(t: str) -> str:
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]", " ", t)


def _brl(v: float) -> str:
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _esc(t: str) -> str:
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _curto(nd: str) -> str:
    return re.sub(r"\s*\(.*$", "", nd)


def _completo(nd: str) -> str:
    m = re.search(r"\((.*?)\)", nd)
    return m.group(1) if m else nd


def _bate(nome: str, alvo: str) -> bool:
    a, b = _n(nome).split(), _n(alvo).split()
    return len(a) >= 2 and len(b) >= 2 and a[0] == b[0] and a[-1] == b[-1]


def dados_vereadores(cfg: Dict[str, Any], state: Dict[str, Any], dias: int = 180) -> List[Dict[str, Any]]:
    lim = datetime.now() - timedelta(days=dias)
    out = []
    viagens = []
    for url, v in (state.get("viagens_cache") or {}).items():
        try:
            ida = datetime.strptime(v.get("ida", ""), "%d/%m/%Y")
            volta = datetime.strptime(v.get("volta") or v["ida"], "%d/%m/%Y")
        except Exception:
            continue
        nd = (volta - ida).days + 1
        if v.get("utilizado", 0) > 0 and nd > 0:
            viagens.append({**v, "url": url, "dias": nd, "por_dia": v["utilizado"] / nd, "dt": ida})
    mediana = statistics.median([v["por_dia"] for v in viagens]) if len(viagens) >= 3 else None
    tce = state.get("tce_hist") or {}
    props = state.get("proposicoes") or {}
    for p in (cfg.get("politicos_junqueiropolis") or {}).get("vereadores", []):
        nd = p.get("nome_destaque", "")
        completo = _completo(nd)
        minhas = [v for v in viagens if v["dt"] >= lim and any(_bate(i, completo) for i in v.get("integrantes", []))]
        pags = []
        for mes, d in tce.items():
            for r in (d.get("pessoas") or {}).get(nd, []):
                try:
                    dtp = datetime.strptime(r["dt"], "%d/%m/%Y")
                except Exception:
                    continue
                if dtp >= lim and r.get("vl", 0) > 0:
                    pags.append({**r, "dtp": dtp})
        n_props = sum(1 for k, v in props.items() if _bate(v.get("autor", ""), completo))
        out.append({"nome": _curto(nd), "completo": completo, "viagens": minhas, "mediana": mediana,
                    "pagamentos": sorted(pags, key=lambda x: x["dtp"], reverse=True), "proposicoes": n_props})
    return out


def investigar_vereadores(tg: Any, chat_id: str, cfg: Dict[str, Any], state: Dict[str, Any], pausa: float = 3.0) -> None:
    dados = dados_vereadores(cfg, state)
    pistas, confere = [], []
    for d in dados:
        for v in d["viagens"]:
            if d["mediana"] and v["por_dia"] >= 1.6 * d["mediana"] and v["por_dia"] >= 400:
                pistas.append(f"• <b>{_esc(d['nome'])}</b>: viagem de {v['ida']} a {v.get('volta') or v['ida']} "
                              f"({v['dias']} dia(s)) gastou {_brl(v['utilizado'])} = {_brl(v['por_dia'])}/dia "
                              f"(<a href=\"{_esc(v['url'])}\">relatório</a>)")
                confere.append(f"• {_esc(d['nome'])}: o padrão das viagens da Câmara é {_brl(d['mediana'])}/dia; "
                               f"essa foi {v['por_dia'] / d['mediana']:.1f}x. "
                               + (f"Devolveu {_brl(v['devolvido'])} do adiantamento. " if v.get("devolvido") else "")
                               + "Vale abrir o PDF e ver hospedagem e transporte.")
        if len(d["viagens"]) >= 3:
            total = sum(v["utilizado"] for v in d["viagens"])
            pistas.append(f"• <b>{_esc(d['nome'])}</b>: {len(d['viagens'])} viagens em 6 meses, total {_brl(total)}")
            confere.append(f"• {_esc(d['nome'])}: viagens oficiais, com relatório publicado. Não é irregular por si só; "
                           "vale ver se o motivo de cada uma está no relatório.")
        if d["pagamentos"]:
            tot = sum(r["vl"] for r in d["pagamentos"])
            ult = d["pagamentos"][0]
            pistas.append(f"• <b>{_esc(d['nome'])}</b>: {len(d['pagamentos'])} pagamento(s) da Prefeitura no nome dele(a) "
                          f"em 6 meses, total {_brl(tot)}; o último {_brl(ult['vl'])} em {ult['dt']} (TCE-SP)")
            confere.append(f"• {_esc(d['nome'])}: o TCE mostra o pagamento mas <b>não informa o motivo</b> "
                           f"(empenho {_esc(ult.get('emp', ''))}). Pode ser serviço prestado, diária ou ressarcimento: "
                           "só o empenho no portal do TCE diz. Não dá para afirmar nada sem abrir.")
    if not pistas:
        tg.send_message(chat_id, f"{SHERLOCK}: Revirei viagens da Câmara, pagamentos no TCE e proposições dos últimos "
                                 "6 meses. Nada fora do padrão nos vereadores. Continuo de olho.")
        return
    tg.send_message(chat_id, f"{SHERLOCK}: Pistas nos vereadores (últimos 6 meses, só dado oficial):\n" + "\n".join(pistas[:8]))
    time.sleep(pausa)
    tg.send_message(chat_id, f"{WATSON}: Conferi cada uma:\n" + "\n".join(confere[:8]))
    time.sleep(pausa)
    mais_viagens = sorted(dados, key=lambda d: sum(v["utilizado"] for v in d["viagens"]), reverse=True)
    mais_props = sorted(dados, key=lambda d: d["proposicoes"], reverse=True)
    linhas = [f"{FOFO}: Resumindo a Câmara:"]
    if mais_viagens and mais_viagens[0]["viagens"]:
        top = mais_viagens[0]
        linhas.append(f"✈️ Quem mais gastou em viagem: <b>{_esc(top['nome'])}</b> "
                      f"({_brl(sum(v['utilizado'] for v in top['viagens']))} em {len(top['viagens'])} viagem(ns)).")
    if mais_props and mais_props[0]["proposicoes"]:
        linhas.append(f"📝 Quem mais apresentou proposições (onde a Câmara informa o autor): "
                      + ", ".join(f"{_esc(d['nome'])} ({d['proposicoes']})" for d in mais_props[:3] if d["proposicoes"]) + ".")
    sem = [d["nome"] for d in dados if not d["viagens"] and not d["pagamentos"]]
    if sem:
        linhas.append("🤫 Sem viagem nem pagamento no nome nos últimos 6 meses: " + ", ".join(_esc(x) for x in sem) + ".")
    linhas.append("<i>Não é acusação: é o que os dados oficiais mostram.</i>")
    tg.send_message(chat_id, "\n".join(linhas))
