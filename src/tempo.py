"""🌦️ Tempo cruzado: INMET (oficial) + 6 modelos (europeu, americano, alemão, canadense, francês, britânico)
+ CPTEC/INPE (oficial, amanhã). Dá um VEREDITO, escreve como notícia rápida, e depois que o horário passa
pergunta "choveu?" para montar o PLACAR de quem acerta mais.

IPMet e Google Tempo não têm acesso aberto (só imagem de radar / serviço pago): não são consultados.
"""
import json
import re
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

HEADERS = {"User-Agent": "Mozilla/5.0 (MonitoramentoJP)"}
MODELOS = {"ecmwf_ifs025": "Europeu (ECMWF)", "gfs_seamless": "Americano (NOAA)", "icon_seamless": "Alemão (DWD)",
           "gem_seamless": "Canadense (GEM)", "meteofrance_seamless": "Francês (Météo-France)",
           "ukmo_seamless": "Britânico (Met Office)"}
INMET = "INMET (oficial)"
MSN = "MSN Clima (Microsoft)"
MSN_URL = {"Junqueirópolis": "https://www.msn.com/pt-br/clima/forecast/in-Junqueir%C3%B3polis,S%C3%A3o-Paulo",
           "Dracena": "https://www.msn.com/pt-br/clima/forecast/in-Dracena,S%C3%A3o-Paulo"}
CIDADES = {"Junqueirópolis": {"ibge": "3526001", "cptec": "2844"}, "Dracena": {"ibge": "3514403", "cptec": "1848"}}
CHUVA_RE = re.compile(r"chuv|pancad|trovo|garoa|tempestade|chuvisc", re.I)
CPTEC_SEM_CHUVA = {"ps", "e", "n", "cl", "nv", "g", "ne", "nd", "pn", "vn"}
CPTEC_TXT = {"c": "chuva", "pc": "pancadas de chuva", "ci": "chuvas isoladas", "ec": "encoberto com chuvas isoladas",
             "pp": "possibilidade de pancadas", "t": "tempestade", "in": "instável", "pn": "parcialmente nublado",
             "n": "nublado", "ps": "sol", "cl": "céu claro", "e": "encoberto", "np": "nublado com pancadas",
             "ch": "chuvoso", "cv": "chuvisco", "psc": "possibilidade de chuva", "vn": "variação de nebulosidade"}
MM = 0.5  # a partir de 0,5 mm na hora conta como "chove"
RESPOSTAS = {"chuva": "🌧️ Choveu", "pingou": "💧 Pingou", "vento": "💨 Só ventou", "nada": "☀️ Não choveu"}


def _get(url: str, timeout: int = 25) -> Any:
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


def _v1(v: float) -> str:
    return f"{v:.1f}".replace(".", ",")


def modelos(lat: float, lon: float, horas: int = 6) -> Tuple[List[str], Dict[str, List[float]]]:
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&hourly=precipitation"
           f"&forecast_hours={horas}&timezone=America%2FSao_Paulo&models=" + ",".join(MODELOS))
    h = json.loads(_get(url))["hourly"]
    return [t[11:13] + "h" for t in h["time"]], {m: [float(x or 0) for x in h.get(f"precipitation_{m}", [])] for m in MODELOS}


def inmet(ibge: str) -> Dict[str, str]:
    d = json.loads(_get(f"https://apiprevmet3.inmet.gov.br/previsao/{ibge}"))
    dia = next(iter(d.get(ibge, {}).values()), {})
    return {p: (dia.get(p) or {}).get("resumo", "") for p in ("manha", "tarde", "noite")}


def cptec_amanha(cid: str) -> str:
    x = _get(f"https://servicos.cptec.inpe.br/XML/cidade/{cid}/previsao.xml")
    m = re.search(r"<tempo>(\w+)</tempo>", x)
    return m.group(1) if m else ""


def msn(nome: str, horas: List[str]) -> List[Tuple[str, float, int, str]]:
    """Le a pagina publica do MSN Clima (hora a hora: chance %, mm, condicao). Horario vem em UTC: -3h."""
    h = _get(MSN_URL[nome], timeout=30)
    out = []
    for m in re.finditer(r'\{"cap":"([^"]*)".{0,1500}?"time":\{"dataType":"Date","dataValue":"([^"]+)"\}', h):
        bloco = m.group(0)
        ra = re.search(r'"rainAmount":"?([\d\.]+)', bloco)
        pr = re.search(r'"precipitation":"(\d+)"', bloco)
        hora_local = (datetime.strptime(m.group(2)[:13], "%Y-%m-%dT%H") - timedelta(hours=3)).strftime("%H") + "h"
        if hora_local in horas:
            out.append((hora_local, float(ra.group(1)) if ra else 0.0, int(pr.group(1)) if pr else 0, m.group(1)))
    return out


def _periodo(hora: int) -> str:
    return "manha" if hora < 12 else "tarde" if hora < 18 else "noite"


PLACAR_REF: Dict[str, Any] = {}  # preenchido com state["tempo"]["placar"] antes de analisar


def _peso(fonte: str) -> float:
    """Credito: depois de 10 conferencias, a fonte pesa pelo quanto acerta (0,2 a 1,5)."""
    ac, tot = (PLACAR_REF.get(fonte) or [0, 0])
    if tot < 10:
        return 1.0
    return max(0.2, min(1.5, 1.5 * ac / tot))


def campea(state: Dict[str, Any]) -> str:
    """Quem mais acerta. Depois de 2 meses e 20 conferencias, vira a fonte PRINCIPAL."""
    banco = state.get("tempo") or {}
    pl = banco.get("placar") or {}
    validos = {f: v for f, v in pl.items() if v[1] >= 5}
    if not validos:
        return ""
    f, (ac, tot) = max(validos.items(), key=lambda kv: (kv[1][0] / kv[1][1], kv[1][1]))
    ini = banco.get("inicio")
    dias = (datetime.now() - datetime.fromisoformat(ini)).days if ini else 0
    if dias >= 60 and tot >= 20:
        return f"⭐ <b>Fonte principal</b> (a que mais acertou em 2 meses): {f}, {round(100 * ac / tot)}% de acerto."
    return f"🏆 Quem mais acerta até agora: {f} ({ac}/{tot})."


def analisar(nome: str, lat: float, lon: float, agora: datetime) -> Dict[str, Any]:
    horas, mods = modelos(lat, lon)
    votos: Dict[str, bool] = {}
    detalhe: Dict[str, str] = {}
    primeiras: List[int] = []
    for m, serie in mods.items():
        if not serie:
            continue
        chove = [i for i, v in enumerate(serie) if v >= MM]
        votos[MODELOS[m]] = bool(chove)
        if chove:
            primeiras.append(chove[0])
            pico = max(range(len(serie)), key=lambda i: serie[i])
            detalhe[MODELOS[m]] = f"{_v1(sum(serie))} mm, pico às {horas[pico]} ({_v1(serie[pico])} mm)"
        else:
            detalhe[MODELOS[m]] = "sem chuva"
    info = CIDADES.get(nome, {})
    try:
        per = inmet(info["ibge"])
        janela = {_periodo(int(h[:2])) for h in horas}
        txt = "; ".join(f"{p}: {per[p]}" for p in ("manha", "tarde", "noite") if p in janela and per.get(p))
        votos[INMET] = any(CHUVA_RE.search(per.get(p, "")) for p in janela)
        detalhe[INMET] = txt or "sem texto"
    except Exception as e:
        print(f"[tempo] INMET {nome}: {e}")
    try:
        pts = msn(nome, horas)
        if pts:
            chove_msn = [p for p in pts if p[1] >= MM or (p[2] >= 70 and CHUVA_RE.search(p[3] + " tempestade" if "Tempest" in p[3] else p[3]))]
            votos[MSN] = bool(chove_msn)
            topo = max(pts, key=lambda p: (p[2], p[1]))
            detalhe[MSN] = (f"{topo[2]}% às {topo[0]}, {_v1(topo[1])} mm ({topo[3].lower()})" if chove_msn
                            else f"sem chuva (máx. {topo[2]}% às {topo[0]})")
            if chove_msn:
                primeiras.append(horas.index(chove_msn[0][0]))
    except Exception as e:
        print(f"[tempo] MSN {nome}: {e}")
    try:
        sig = cptec_amanha(info["cptec"])
        amanha = CPTEC_TXT.get(sig, sig)
    except Exception as e:
        print(f"[tempo] CPTEC {nome}: {e}")
        amanha = ""
    sim = sum(votos.values())
    total = len(votos)
    pesos = {f: _peso(f) for f in votos}
    frac = sum(pesos[f] for f, v in votos.items() if v) / max(0.01, sum(pesos.values()))
    nivel = "provável" if total and frac >= 0.5 else "possível" if sim >= 2 or frac >= 0.25 else "improvável"
    hora_ini = horas[sorted(primeiras)[len(primeiras) // 2]] if primeiras else ""
    maximo = max((max(s) for s in mods.values() if s), default=0.0)
    return {"cidade": nome, "horas": horas, "votos": votos, "detalhe": detalhe, "sim": sim, "total": total,
            "nivel": nivel, "hora": hora_ini, "max_mm": maximo, "amanha": amanha}


def noticia(a: Dict[str, Any], agora: datetime) -> str:
    cid = a["cidade"].upper()
    if a["nivel"] == "provável":
        manchete = f"Chuva deve chegar a {a['cidade']}" + (f" por volta das {a['hora']}" if a["hora"] else "")
    elif a["nivel"] == "possível":
        manchete = f"Pode chover em {a['cidade']}" + (f" a partir das {a['hora']}" if a["hora"] else "") + ", mas as previsões não batem"
    else:
        manchete = f"Sem chuva prevista para {a['cidade']} nas próximas horas"
    linhas = [f"🗞️ <b>{cid}, {agora.strftime('%Hh%M')}</b> — {manchete}.",
              f"<b>Veredito: chuva {a['nivel'].upper()}</b> ({a['sim']} de {a['total']} fontes preveem chuva "
              f"entre {a['horas'][0]} e {a['horas'][-1]}).",
              "📡 O que cada uma diz:"]
    for f, ok in a["votos"].items():
        linhas.append(f"{'🌧️' if ok else '🌤️'} {f}: {a['detalhe'].get(f, '')}")
    if a["amanha"]:
        linhas.append(f"📅 Amanhã, segundo o CPTEC/INPE (oficial): {a['amanha']}.")
    linhas.append("<i>O Windy mostra os mesmos modelos europeu, americano e alemão. IPMet e Google Tempo não têm acesso "
                  "aberto. Passado o horário, eu pergunto se choveu para ver quem acertou.</i>")
    return "\n".join(linhas)


def coletar(cfg: Dict[str, Any], state: Dict[str, Any], agora: datetime) -> List[Dict[str, Any]]:
    """Manda a notícia quando chuva é provável/possível (de novo só se o veredito piorar ou após 3 h)."""
    items: List[Dict[str, Any]] = []
    banco = state.setdefault("tempo", {"previsoes": [], "placar": {}, "ultimo": {}})
    ordem = ["improvável", "possível", "provável"]
    for _k, cidade in (cfg.get("cidades") or {}).items():
        nome = cidade.get("nome", "")
        if nome not in CIDADES:
            continue
        try:
            a = analisar(nome, cidade["lat"], cidade["lon"], agora)
        except Exception as e:
            print(f"[tempo] {nome}: {e}")
            continue
        if a["nivel"] == "improvável" or (a["nivel"] == "possível" and a["max_mm"] < 1.0):
            continue
        ult = banco["ultimo"].get(nome) or {}
        recente = ult.get("em") and (agora.replace(tzinfo=None) - datetime.fromisoformat(ult["em"])).total_seconds() < 3 * 3600
        if recente and ordem.index(a["nivel"]) <= ordem.index(ult.get("nivel", "improvável")):
            continue
        banco["ultimo"][nome] = {"nivel": a["nivel"], "em": agora.replace(tzinfo=None).isoformat(timespec="minutes")}
        pid = f"{nome[:4].lower()}{agora.strftime('%m%d%H%M')}"
        fim = (agora.replace(minute=0, second=0, microsecond=0) + timedelta(hours=len(a["horas"])))
        banco["previsoes"].append({"id": pid, "cidade": nome, "inicio": a["horas"][0], "fim": fim.replace(tzinfo=None).isoformat(),
                                   "hora": a["hora"], "votos": a["votos"], "nivel": a["nivel"], "conferida": False})
        banco["previsoes"] = banco["previsoes"][-60:]
        badge = cidade.get("badge", "")
        items.append({
            "id": "tempo_" + pid, "priority": 1 if a["nivel"] == "provável" and a["max_mm"] >= 7.6 else 2,
            "etiqueta": f"🌦️ TEMPO — {nome.upper()}",
            "tag_header": f"{badge} 🌦️ TEMPO NAS PRÓXIMAS HORAS — VEREDITO CRUZADO",
            "titulo": f"{nome}: chuva {a['nivel']}" + (f" a partir das {a['hora']}" if a["hora"] else ""),
            "resumo": noticia(a, agora),
            "fonte": "INMET (oficial) + CPTEC/INPE (oficial) + 6 modelos meteorológicos",
            "link": f"https://portal.inmet.gov.br/",
            "data_dado": agora.strftime("%d/%m/%Y %H:%M"),
        })
    return items


def placar_txt(state: Dict[str, Any]) -> str:
    pl = (state.get("tempo") or {}).get("placar") or {}
    if not pl:
        return "📊 Placar ainda vazio: ele enche conforme você responde \"choveu?\" depois de cada previsão."
    ordem = sorted(pl.items(), key=lambda kv: (kv[1][0] / max(1, kv[1][1]), kv[1][1]), reverse=True)
    linhas = ["📊 <b>Placar de acerto (pelas suas respostas):</b>"]
    for i, (f, (ac, tot)) in enumerate(ordem, 1):
        linhas.append(f"{i}. {f}: {ac}/{tot} ({round(100 * ac / max(1, tot))}%)")
    return "\n".join(linhas)


def verificar(tg: Any, chat_id: str, state: Dict[str, Any], agora: datetime) -> int:
    """Passou o horário da previsão: pergunta no grupo se choveu (botões)."""
    banco = state.get("tempo") or {}
    feitos = 0
    for p in banco.get("previsoes", []):
        if p.get("conferida") or datetime.fromisoformat(p["fim"]) > agora.replace(tzinfo=None):
            continue
        p["conferida"] = True
        fim_h = datetime.fromisoformat(p["fim"]).strftime("%Hh")
        botoes = [[{"text": t, "callback_data": f"tempo:{p['id']}:{k}"} for k, t in list(RESPOSTAS.items())[:2]],
                  [{"text": t, "callback_data": f"tempo:{p['id']}:{k}"} for k, t in list(RESPOSTAS.items())[2:]]]
        txt = (f"⏰ <b>{p['cidade']}</b>: a previsão dizia chuva <b>{p['nivel']}</b> até as {fim_h}. Passou a hora. "
               f"<b>Choveu ou não?</b>")
        tg.send_message(chat_id, txt, reply_markup={"inline_keyboard": botoes})
        feitos += 1
    return feitos


def responder(state: Dict[str, Any], pid: str, resp: str) -> str:
    banco = state.setdefault("tempo", {"previsoes": [], "placar": {}, "ultimo": {}})
    p = next((x for x in banco.get("previsoes", []) if x["id"] == pid), None)
    if not p or resp not in RESPOSTAS:
        return "Essa previsão já saiu da memória."
    if p.get("resposta"):
        return f"Já registrado: {RESPOSTAS[p['resposta']]}.\n\n" + placar_txt(state)
    p["resposta"] = resp
    choveu = resp in ("chuva", "pingou")
    acertou = []
    for fonte, previu in p["votos"].items():
        ac, tot = banco["placar"].get(fonte, [0, 0])
        ok = (previu == choveu)
        banco["placar"][fonte] = [ac + (1 if ok else 0), tot + 1]
        if ok:
            acertou.append(fonte)
    return (f"✅ Registrado: {RESPOSTAS[resp]} em {p['cidade']}.\n"
            f"Acertaram: {', '.join(acertou) or 'ninguém'}.\n\n" + placar_txt(state))


def agora_txt(cfg: Dict[str, Any], agora: datetime) -> str:
    """/tempo: veredito na hora para as duas cidades."""
    partes = []
    for _k, cidade in (cfg.get("cidades") or {}).items():
        if cidade.get("nome") in CIDADES:
            try:
                partes.append(noticia(analisar(cidade["nome"], cidade["lat"], cidade["lon"], agora), agora))
            except Exception as e:
                partes.append(f"{cidade['nome']}: não consegui consultar agora ({e}).")
    return "\n\n".join(partes)


# ---------------------------------------------------------------- versao enxuta: 1 mensagem so (+ botao de detalhes)
def rodar(tg: Any, chat_id: str, cfg: Dict[str, Any], state: Dict[str, Any], agora: datetime) -> bool:
    """A cada 15 min analisa as duas cidades; se vier chuva, manda UMA mensagem curta com botao '📊 Ver detalhes'."""
    banco = state.setdefault("tempo", {"previsoes": [], "placar": {}, "ultimo": {}})
    banco.setdefault("inicio", agora.replace(tzinfo=None).isoformat(timespec="minutes"))
    PLACAR_REF.clear()
    PLACAR_REF.update(banco.get("placar") or {})
    ult_an = banco.get("ultima_analise")
    if ult_an and (agora.replace(tzinfo=None) - datetime.fromisoformat(ult_an)).total_seconds() < 15 * 60:
        return False
    banco["ultima_analise"] = agora.replace(tzinfo=None).isoformat(timespec="minutes")
    ordem = ["improvável", "possível", "provável"]
    linhas, detalhes, amanha = [], [], ""
    for _k, cidade in (cfg.get("cidades") or {}).items():
        nome = cidade.get("nome", "")
        if nome not in CIDADES:
            continue
        try:
            a = analisar(nome, cidade["lat"], cidade["lon"], agora)
        except Exception as e:
            print(f"[tempo] {nome}: {e}")
            continue
        amanha = amanha or a["amanha"]
        detalhes.append(noticia(a, agora))
        if a["nivel"] == "improvável" or (a["nivel"] == "possível" and a["max_mm"] < 1.0):
            continue
        ult = banco["ultimo"].get(nome) or {}
        recente = ult.get("em") and (agora.replace(tzinfo=None) - datetime.fromisoformat(ult["em"])).total_seconds() < 3 * 3600
        if recente and ordem.index(a["nivel"]) <= ordem.index(ult.get("nivel", "improvável")):
            continue
        banco["ultimo"][nome] = {"nivel": a["nivel"], "em": agora.replace(tzinfo=None).isoformat(timespec="minutes")}
        pid = f"{nome[:4].lower()}{agora.strftime('%m%d%H%M')}"
        fim = agora.replace(minute=0, second=0, microsecond=0) + timedelta(hours=len(a["horas"]))
        banco["previsoes"].append({"id": pid, "cidade": nome, "inicio": a["horas"][0], "fim": fim.replace(tzinfo=None).isoformat(),
                                   "hora": a["hora"], "votos": a["votos"], "nivel": a["nivel"], "conferida": False})
        banco["previsoes"] = banco["previsoes"][-60:]
        forte_ = a["max_mm"] >= 7.6 and a["nivel"] == "provável"
        trovoada = any(re.search(r"trovo|tempest", t, re.I) for t in a["detalhe"].values())
        bola = ("🔴⛈️" if forte_ else "🟠⛈️" if a["nivel"] == "provável" and trovoada else
                "🟠🌧️" if a["nivel"] == "provável" else "🟡🌦️")
        forte = " (pode ser FORTE)" if forte_ else ""
        quando = ("a qualquer momento" if a["hora"] and int(a["hora"][:2]) <= agora.hour else
                  f"a partir das {a['hora']}" if a["hora"] else "")
        linhas.append(f"{bola} <b>{nome}</b>: chuva <b>{a['nivel']}</b>" + (f" {quando}" if quando else "")
                      + f" ({a['sim']} de {a['total']} fontes){forte}")
    if not linhas:
        return False
    did = agora.strftime("%m%d%H%M")
    banco.setdefault("detalhes", {})[did] = "\n\n".join(detalhes)
    for k in list(banco["detalhes"])[:-6]:
        banco["detalhes"].pop(k, None)
    txt = (f"🌦️ <b>TEMPO — {agora.strftime('%Hh%M')}</b>\n" + "\n".join(linhas)
           + "\n<i>Conferi INMET e CPTEC (oficiais), MSN Clima e 6 modelos (europeu, americano, alemão, canadense, "
             "francês e britânico; o Windy usa estes mesmos modelos).</i>"
           + (f"\n{campea(state)}" if campea(state) else "")
           + (f"\n📅 Amanhã (CPTEC): {amanha}." if amanha else ""))
    tg.send_message(chat_id, txt, reply_markup={"inline_keyboard": [[{"text": "📊 Ver detalhes", "callback_data": f"tempo:det:{did}"}]]})
    return True


def detalhes_txt(state: Dict[str, Any], did: str) -> str:
    return ((state.get("tempo") or {}).get("detalhes") or {}).get(did) or "Esses detalhes já saíram da memória: mande /tempo."
