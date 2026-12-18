"""
IOF 3.0 (IdoSell, z rozszerzeniami) -> RSS / Google Shopping + WSZYSTKIE publiczne atrybuty.
Streaming (iterparse), wiec dziala dla plikow ponad 100 MB bez duzego zuzycia pamieci.

NIE trafiaja do feedu (feed jest publiczny): ceny hurtowe / POS / minimalne / zakupu,
lokalizacje magazynowe, kody zewnetrzne i dostawca, opinie i pytania klientow (maile, IP).
Waluta i jezyk tekstow zostaja takie, jakie sa w pliku (np. EUR i niemiecki).
"""
import re
from collections import Counter
from decimal import Decimal, InvalidOperation

from lxml import etree

import ceneo
from ceneo import Slugger, esc, plain

IAI = "{http://www.iai-shop.com/developers/iof/extensions.phtml}"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
DEFAULT_CURRENCY = "EUR"
PREFERRED_LANG = "ger"
MAX_IMAGES = 10
# True = w linkach ".feed10001.html" -> ".html" (zeby wejscia nie byly liczone jako ruch z feedu)
STRIP_SOURCE_SUFFIX = False
# Parametry techniczne IdoSell bez znaczenia dla klienta
JUNK_CONTEXTS = {"CONTEXT_SAFETY_STATEMENT", "CONTEXT_MAX_QUANTITY_PER_RETAIL_ORDER",
                 "CONTEXT_MAX_QUANTITY_PER_WHOLESALE_ORDER", "CONTEXT_COLOR"}
EXCLUDE_PARAMS: set = set()   # nazwy parametrow do pominiecia, np. {"Produkt-Code"}

FIXED = ["kategorie_1", "kategorie_2", "kategorie_3", "kurzbeschreibung", "artikelnummer", "produkttyp",
         "einheit", "varianten", "sku_varianten", "ean_varianten", "lagerbestand", "uvp", "omnibus_preis",
         "angebot", "angebot_start", "angebot_ende", "lieferzeit_tage", "bewertung_durchschnitt",
         "bewertung_anzahl", "anhang_url", "anhang_name", "verwandte_produkte", "erstellt_am", "geaendert_am"]
ceneo.RESERVED |= set(FIXED) | {"color", "size"}


DE = str.maketrans({"ß": "ss", "ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"})


def D(v):
    try:
        d = Decimal(str(v).strip())
        return d
    except (InvalidOperation, AttributeError):
        return None


def pick(parent, tag):
    """Tekst elementu w preferowanym jezyku (albo pierwszy niepusty)."""
    if parent is None:
        return ""
    items = parent.findall(tag)
    for it in items:
        if it.get(XML_LANG) == PREFERRED_LANG and (it.text or "").strip():
            return it.text
    for it in items:
        if (it.text or "").strip():
            return it.text
    return ""


def convert(src, out) -> tuple[int, Counter]:
    slug = Slugger()
    fields: Counter = Counter()
    seen = set()
    n = 0
    with open(out, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<rss xmlns:g="http://base.google.com/ns/1.0" version="2.0">\n<channel>\n'
                '<title>IdoSell IOF to Doofinder</title>\n<link>https://www.idosell.com</link>\n<description>Doofinder feed</description>\n')
        for _, el in etree.iterparse(str(src), events=("end",), tag="product", huge_tree=True):
            if el.find("card") is None:     # odwolania w zestawach itp. - nie sa produktami
                continue
            pid = (el.get("id") or "").strip()
            if not pid or pid in seen:
                raise ValueError(f"Brak lub zduplikowane id produktu: {pid!r}")
            seen.add(pid)
            cur = (el.get("currency") or DEFAULT_CURRENCY).strip()
            money = lambda d: f"{d:.2f} {cur}"
            o = []
            add = lambda tag, val: o.append((tag, str(val))) if val not in ("", None) else None

            d = el.find("description")
            name = plain(pick(d, "name"))
            if not name:
                fields["_pominiete_bez_nazwy"] += 1   # produkt bez nazwy nie nadaje sie do wyszukiwarki
                continue
            long_d, short_d = plain(pick(d, "long_desc")), plain(pick(d, "short_desc"))
            sizes = el.findall("sizes/size")

            # --- ceny
            price = D((el.find("price").get("gross") if el.find("price") is not None else None))
            regular = None
            promo = el.find("promotion")
            for cand in (promo.find("price/normal_retail_price") if promo is not None else None,
                         el.find("strikethrough_retail_price")):
                v = D(cand.get("gross")) if cand is not None else None
                if v and price and v > price:
                    regular = v
                    break
            if price is not None:
                add("g:price", money(regular if regular else price))
                if regular:
                    add("g:sale_price", money(price))

            # --- dostepnosc
            av = [s.get("available") for s in sizes]
            add("g:availability", "in stock" if "in_stock" in av else "backorder" if "on_order" in av else "out of stock")

            # --- identyfikatory
            gtin = ""
            eans = []
            for s in sizes:
                c = re.sub(r"\s", "", s.get("code_producer") or "")
                if c.isdigit() and len(c) in (8, 12, 13, 14):
                    eans.append(c)
            gtin = eans[0] if eans else ""
            producer = (el.find("producer").get("name") if el.find("producer") is not None else "") or ""
            link = el.find("card").get("url") or ""
            if STRIP_SOURCE_SUFFIX:
                link = re.sub(r"\.feed\d+\.html$", ".html", link)
            head = [("g:id", pid), ("g:title", name), ("g:link", link)]
            o[:0] = head
            add("g:brand", producer.strip())
            add("g:gtin", gtin)
            add("g:mpn", el.get("code_on_card") or el.get("code_producer") or "")
            add("g:condition", "new")

            # --- zdjecia
            imgs = sorted(el.findall("images/large/image"),
                          key=lambda i: int(i.get(IAI + "priority") or 99) if (i.get(IAI + "priority") or "9").isdigit() else 99)
            urls = [i.get("url") for i in imgs if (i.get("url") or "").strip()]
            if urls:
                add("g:image_link", urls[0])
                for u in urls[1:MAX_IMAGES]:
                    add("g:additional_image_link", u)

            add("g:description", long_d or short_d or name)
            if long_d and short_d:
                add("kurzbeschreibung", short_d)

            # --- kategorie (niemieckie sciezki z nawigacji sklepu)
            paths = []
            for it in el.iter(IAI + "item"):
                t = re.sub(r"\s*\\\s*", ">", (it.get("textid") or "").strip())
                if t and t not in paths:
                    paths.append(t)
            if not paths:
                cn = (el.find("category").get("name") if el.find("category") is not None else "") or ""
                if cn and not cn.startswith("*"):
                    paths = [cn]
            for p in paths[:5]:
                add("g:product_type", p)
            if paths:
                main = max(paths, key=lambda p: p.count(">"))
                for i, part in enumerate(main.split(">")[:3], 1):
                    add(f"kategorie_{i}", part.strip())

            grp = el.find("group")
            add("g:item_group_id", grp.get("id") if grp is not None else "")
            w = D(sizes[0].get("weight")) if sizes else None
            if w and w > 0:
                add("g:shipping_weight", f"{w:f} g".replace(".000000", ""))

            # --- warianty / stany / ceny dodatkowe
            names = [s.get("name") for s in sizes if (s.get("name") or "").strip()]
            if not (len(names) == 1 and names[0].lower().startswith("uniw")):
                for x in dict.fromkeys(names):
                    add("varianten", x)
            for s in sizes:
                add("sku_varianten", s.get("code"))
            for e in dict.fromkeys(eans):
                add("ean_varianten", e)
            stock = Decimal(0)
            for s in sizes:
                for st in s.findall("stock"):
                    q = D(st.get("quantity"))
                    if q and q > 0:
                        stock += q
            add("lagerbestand", int(stock) if stock else "")
            srp = el.find("srp")
            v = D(srp.get("gross")) if srp is not None else None
            if v and v > 0:
                add("uvp", money(v))
            om = el.find(IAI + "omnibus_price_retail/" + IAI + "site")
            v = D(om.get("gross")) if om is not None else None
            if v and v > 0:
                add("omnibus_preis", money(v))
            if promo is not None:
                add("angebot", "ja")
                add("angebot_start", (promo.get("start_date") or "")[:10])
                add("angebot_ende", (promo.get("ending_date") or "")[:10])
            dt = el.find(IAI + "delivery_time")
            add("lieferzeit_tage", dt.get("value") if dt is not None else "")
            add("artikelnummer", el.get("code_on_card") or "")
            add("produkttyp", (el.get("type") or "").strip())
            u = el.find("unit")
            add("einheit", u.get("name") if u is not None else "")
            for tag, key in (("date_created", "erstellt_am"), ("modification_date", "geaendert_am")):
                x = el.find(IAI + tag)
                add(key, (x.get("datetime") or "")[:10] if x is not None else "")

            # --- oceny (tylko srednia i liczba, bez danych osobowych)
            notes = []
            for op in el.iter(IAI + "opinion"):
                try:
                    if (op.findtext("status") or "y").strip().lower() in ("y", "yes"):
                        notes.append(int(op.findtext("note")))
                except (TypeError, ValueError):
                    pass
            if notes:
                add("bewertung_durchschnitt", f"{sum(notes) / len(notes):.1f}")
                add("bewertung_anzahl", len(notes))

            for fl in el.findall("attachments/file"):
                add("anhang_url", fl.get("url"))
                add("anhang_name", (fl.findtext("name") or "").strip())
            for ap in el.iter(IAI + "product"):
                add("verwandte_produkte", ap.get("id"))

            # --- podmiot odpowiedzialny (GPSR)
            re_ = el.find(IAI + "responsible_entity")
            if re_ is not None:
                for ch in re_:
                    if not isinstance(ch.tag, str):
                        continue
                    pre = "verantwortlich_" + etree.QName(ch).localname
                    g = lambda t: (ch.findtext(t) or "").strip()
                    street = " ".join(x for x in (g("street"), g("number")) if x)
                    place = " ".join(x for x in (g("zipcode"), g("city")) if x)
                    add(pre, g("name"))
                    add(pre + "_adresse", ", ".join(x for x in (street, place, g("country")) if x))
                    add(pre + "_email", g("mail"))

            # --- wszystkie parametry produktu
            color_done = False
            for p in el.findall("parameters/parameter"):
                pname = (p.get("name") or "").strip()
                if not pname or pname in EXCLUDE_PARAMS or (p.get("context_id") or "") in JUNK_CONTEXTS:
                    continue
                vals = [(v.get("name") or "").strip() for v in p.findall("value")]
                vals = [v for v in vals if v]
                tag = slug(pname.translate(DE))
                for v in vals:
                    add(tag, v)
                if pname.lower() in ("farbe", "color", "kolor") and vals and not color_done:
                    add("g:color", vals[0])
                    color_done = True

            f.write("<item>\n")
            for tag, val in o:
                f.write(f"<{tag}>{esc(val)}</{tag}>\n")
                fields[tag] += 1
            f.write("</item>\n")
            n += 1
            el.clear()
            while el.getprevious() is not None:
                del el.getparent()[0]
        f.write("</channel>\n</rss>\n")
    if n == 0:
        raise ValueError("W pliku IOF nie znaleziono zadnych produktow.")
    return n, fields
