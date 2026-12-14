"""Conferencia automatica dos detetives em TODAS as pistas reais das ultimas edicoes (rodar antes de publicar).
Uso: cd src && python ../tests/conferencia_detetives.py"""
import json
import re
import sys

sys.path.insert(0, ".")
import detetives as dt  # noqa: E402
import emendas  # noqa: E402

dt.time.sleep = lambda x: None
emendas.empresa_punida = lambda n: []
tce = json.load(open("../state/tce_hist.json", encoding="utf-8"))["tce_hist"]
q = json.load(open("../state/state.json", encoding="utf-8"))["queue"]
dt.DATAS.update({it["link"]: it.get("data_dado", "") for it in q.values() if str(it.get("id", "")).startswith("do_")})
falhas, n = [], 0
for cid in ("junqueiropolis", "dracena"):
    for url in dt.edicoes_recentes(cid, 2):
        ed = dt.ler_edicao(url, {})
        for p in dt.pistas_da_edicao(cid, ed):
            n += 1
            s_ = dt.fala_sherlock(p)
            w = dt.fala_watson(p, tce, {})
            f_ = dt.fala_fofoqueiro(p, w)
            tudo = s_ + w["texto"] + f_
            nome = p["empresa"][:40]
            # 1) nao somar item + total do mesmo contrato
            contratos = [re.search(r"contrato n[º°o]?\s*([\d/\.]+)", i["para"], re.I) for i in p["itens"]]
            nums = [c.group(1) for c in contratos if c]
            if len(nums) != len(set(nums)):
                falhas.append(f"{nome}: mesmo contrato contado 2x")
            # 2) itens no PDF mas 'nao detalha'
            ex = next((i.get("extrato") for i in p["itens"] if i.get("extrato")), {}) or {}
            if (ex.get("itens") or ex.get("itens_det")) and "não detalha" in w["texto"]:
                falhas.append(f"{nome}: PDF tem itens mas Watson disse 'não detalha'")
            # 3) textos quebrados
            for ruim in ("por mais o", "None", "nan ", "  ,", "<b></b>", "&lt;b&gt;"):
                if ruim in tudo:
                    falhas.append(f"{nome}: texto quebrado '{ruim}'")
            # 4) data da edicao
            if not ed.get("data"):
                falhas.append(f"{nome}: sem data da edição ({url})")
            if "O extrato não detalha" in w["texto"]:
                falhas.append(f"{nome}: sem 'o que fornece' (conferir o PDF)")
            for cortado in re.findall(r"\(([^)]{0,30})$", w["texto"]):
                falhas.append(f"{nome}: parentese aberto '{cortado}'")
            if "Quem é" not in w["texto"]:
                falhas.append(f"{nome}: Watson sem 'Quem é'")
print(f"Conferidas {n} pistas reais.")
print("\n".join(sorted(set(falhas))) or "OK: nenhuma falha.")
sys.exit(1 if falhas else 0)
