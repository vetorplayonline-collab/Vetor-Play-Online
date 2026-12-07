"""Junta os alertas da Defesa Civil (Idap) e os avisos do INMET num arquivo pequeno para o app.
Roda no GitHub (.github/workflows/alertas.yml). Versao de 07/12/2026 (v4, arquivo mais leve). So usa a biblioteca padrao do Python."""
import datetime as dt, gzip, json, re, sys, time, urllib.request
import xml.etree.ElementTree as ET

IDAP = "https://idapfile.mdr.gov.br/idap/api/rss/cap"
INMET = "https://apiprevmet3.inmet.gov.br/avisos/rss"
NIVEL = {"Minor": 1, "Moderate": 2, "Severe": 3, "Extreme": 4}


def baixar(url):
    req = urllib.request.Request(url, headers={"User-Agent": "VetorPlayOnline-alertas/1.0", "Accept-Encoding": "gzip"})
    for tentativa in range(3):
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                b = r.read()
            return gzip.decompress(b) if b[:2] == b"\x1f\x8b" else b
        except Exception:
            if tentativa == 2:
                raise
            time.sleep(5)


def nome(e):
    return e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""


def filhos(e, n):
    return [x for x in e if nome(x) == n]


def txt(e, n):
    f = filhos(e, n)
    return " ".join((f[0].text or "").split()) if f else ""


def seg(s):
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone(dt.timedelta(hours=-3)))
        return int(d.timestamp())
    except ValueError:
        return 0


def simplificar(p, tol):
    """Douglas-Peucker sem recursao: menos pontos, mesmo desenho."""
    if len(p) < 5:
        return p
    meio = max(range(len(p)), key=lambda i: (p[i][0] - p[0][0]) ** 2 + (p[i][1] - p[0][1]) ** 2)
    manter = {0, meio, len(p) - 1}
    pilha = [(0, meio), (meio, len(p) - 1)]
    while pilha:
        a, b = pilha.pop()
        (y1, x1), (y2, x2) = p[a], p[b]
        dy, dx = y2 - y1, x2 - x1
        comp = dy * dy + dx * dx
        pior, k = 0, None
        for i in range(a + 1, b):
            t = max(0, min(1, ((p[i][0] - y1) * dy + (p[i][1] - x1) * dx) / comp)) if comp else 0
            d = (p[i][0] - y1 - t * dy) ** 2 + (p[i][1] - x1 - t * dx) ** 2
            if d > pior:
                pior, k = d, i
        if k is not None and pior > tol * tol:
            manter.add(k)
            pilha += [(a, k), (k, b)]
    return [p[i] for i in sorted(manter)]


def poligono(s, tol, limite):
    pts = []
    for par in s.split():
        try:
            la, lo = map(float, par.split(","))
        except ValueError:
            continue
        pts.append((la, lo))
    if len(pts) < 3:
        return None
    # Contornos muito detalhados deixam o arquivo pesado para TV Box: simplifica ate caber no limite de pontos
    p = simplificar(pts, tol)
    while len(p) > limite and tol < 0.2:
        tol *= 1.5
        p = simplificar(pts, tol)
    return [round(v, 3) for q in p for v in q] if len(p) >= 3 else None


def ler_alerta(al, fonte, tol):
    """Devolve (registro ou None, ids cancelados ou substituidos)."""
    tipo, ident = txt(al, "msgType"), txt(al, "identifier")
    troca = []
    if tipo in ("Cancel", "Update"):
        troca = [r.split(",")[1] for r in txt(al, "references").split() if r.count(",") >= 2]
    if txt(al, "status") not in ("", "Actual") or tipo == "Cancel" or not ident:
        return None, troca if txt(al, "status") in ("", "Actual") else []
    infos = filhos(al, "info")
    info = next((i for i in infos if txt(i, "language").lower().startswith("pt")), infos[0] if infos else None)
    if info is None:
        return None, troca
    fim = seg(txt(info, "expires"))
    pol, cod = [], set()
    for area in filhos(info, "area"):
        for p in filhos(area, "polygon"):
            q = poligono(p.text or "", tol, 40 if fonte == "Defesa Civil" else 120)
            if q:
                pol.append(q)
        if fonte == "Defesa Civil":
            for g in filhos(area, "geocode"):
                cod.update(re.findall(r"\b\d{7}\b", txt(g, "value")))
    if cod and len(pol) > 5:
        # Com o codigo do municipio, o app ja acha a cidade: ficam so os 5 maiores contornos
        pol = sorted(pol, key=lambda q: (max(q[::2]) - min(q[::2])) * (max(q[1::2]) - min(q[1::2])), reverse=True)[:5]
    if not pol and not cod:
        return None, troca
    texto = txt(info, "description") or txt(info, "headline")
    inst = txt(info, "instruction")
    if inst and inst not in texto:
        texto += " " + inst
    return {"id": ident, "f": fonte, "e": txt(info, "event") or txt(info, "headline")[:80] or "Alerta", "t": texto[:350],
            "n": NIVEL.get(txt(info, "severity"), 2), "s": seg(txt(info, "onset") or txt(info, "effective") or txt(al, "sent")),
            "x": fim, "p": pol, "m": sorted(cod)}, troca


def alertas_do_xml(raiz):
    """Acha os <alert> dentro do feed, como elementos ou como texto."""
    achou = [e for e in raiz.iter() if nome(e) == "alert"]
    if achou:
        return achou
    for e in raiz.iter():
        t = (e.text or "").strip()
        if t.startswith("<") and "alert" in t[:300]:
            try:
                sub = ET.fromstring(re.sub(r"^<\?xml[^>]*\?>", "", t).strip())
                achou += [x for x in sub.iter() if nome(x) == "alert"]
            except ET.ParseError:
                pass
    return achou


def links(raiz):
    out = []
    for e in raiz.iter():
        if nome(e) in ("item", "entry"):
            l = next((x for x in e if nome(x) == "link"), None)
            u = (l.get("href") or (l.text or "").strip()) if l is not None else ""
            if u.startswith("https://"):
                out.append(u)
    return list(dict.fromkeys(out))


def coletar(fonte, url, velhos, tol):
    """Devolve os alertas da fonte, somando os que sairam do feed mas ainda valem."""
    raiz = ET.fromstring(baixar(url))
    alertas, lks = alertas_do_xml(raiz), links(raiz)
    if not alertas and lks:
        host, falhas = url.split("/")[2], 0
        lks = [u for u in lks if u.split("/")[2] == host][:150]
        for u in lks:
            try:
                alertas += alertas_do_xml(ET.fromstring(baixar(u)))
            except Exception as e:
                falhas += 1
                print("  falhou", u, e)
        # Faltou algum aviso: nao da para afirmar que esta tudo conferido
        if falhas or not alertas:
            raise RuntimeError(f"{falhas} avisos sem resposta, {len(alertas)} lidos")
    itens = sum(1 for e in raiz.iter() if nome(e) in ("item", "entry"))
    if itens and not alertas:
        raise RuntimeError("feed veio num formato desconhecido")
    # O INMET lista tudo que esta valendo; o feed da Idap guarda so umas 12 h
    res = {a["id"]: a for a in velhos if a["f"] == fonte and sum(map(len, a["p"])) < 4000} if fonte == "Defesa Civil" else {}
    fora = set()
    for al in alertas:
        r, troca = ler_alerta(al, fonte, tol)
        fora.update(troca)
        if r:
            res[r["id"]] = r
    print(f"{fonte}: {len(alertas)} no feed, {len(res)} lidos")
    return [a for k, a in res.items() if k not in fora]


def main(arq):
    agora = int(time.time())
    try:
        velho = json.load(open(arq, encoding="utf-8"))
    except (OSError, ValueError):
        velho = {"f": {}, "a": []}
    f, saida = dict(velho["f"]), []
    for fonte, chave, url, tol in (("Defesa Civil", "dc", IDAP, 0.002), ("INMET", "inmet", INMET, 0.01)):
        try:
            saida += coletar(fonte, url, velho["a"], tol)
            f[chave] = agora
        except Exception as e:
            print(f"ERRO {fonte}: {e!r}")
            saida += [a for a in velho["a"] if a["f"] == fonte]
    saida = [a for a in saida if a["x"] > agora]
    json.dump({"g": agora, "f": f, "a": saida}, open(arq, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(len(saida), "alertas valendo")


if __name__ == "__main__":
    main(sys.argv[1])
