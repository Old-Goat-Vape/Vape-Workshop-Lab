"""Extract supported supplier formats into reviewable price lines."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
import re


MAX_PDF_BYTES = 5 * 1024 * 1024
MAX_EMAIL_CHARS = 50_000
_CENTS = Decimal("0.01")
_AMOUNT = r"\d[\d ,.]*[,.]\d{2}"
_PDF_ROW = re.compile(
    rf"^(.+?)\s{{2,}}[×x]\s*(\d+)\s{{2,}}R\s*({_AMOUNT})\s{{2,}}R\s*({_AMOUNT})\s*$",
    re.I | re.M,
)
_EMAIL_ROW = re.compile(r"^(.+?)\s+[-–—]\s*(.*?)\s*:\s*R\s*([\d ,.]+)\s*$", re.I | re.M)
_VOLUME = re.compile(r"(?<![\w/])(\d+(?:[.,]\d+)?)\s*(ml|litres?|liters?|l)\b", re.I)
_BRAND = r"BLCK|CAP|TFA|FA|FLV|FW|INW|LB|BV|VT|SSA|OOO|PUR|WF|WS|JF|RF"


@dataclass(frozen=True)
class Line:
    description: str
    quantity: int
    pack_size: Decimal | None
    unit: str
    total: Decimal
    brand: str = ""
    name: str = ""
    role: str = ""


@dataclass(frozen=True)
class Document:
    supplier: str
    channel: str
    kind: str
    reference: str
    dated: str
    lines: list[Line]
    total: Decimal
    vat_mode: str
    vat_factor: Decimal = Decimal(1)
    delivery: Decimal | None = None
    linked_reference: str = ""


def money(value: str) -> Decimal:
    raw = re.sub(r"\s+", "", value)
    if not re.fullmatch(r"\d[\d.,]*", raw):
        raise ValueError("Enter a non-negative amount in rand.")
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".") if raw.rfind(",") > raw.rfind(".") else raw.replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d{1,2})?", raw):
        raise ValueError("Enter an amount with up to two decimal places.")
    result = Decimal(raw)
    if result > 10_000_000:
        raise ValueError("Amount exceeds the supported range.")
    return result.quantize(_CENTS)


def _line(description: str, pack: str, count: int, total: Decimal) -> Line:
    if not 1 <= count <= 1_000_000:
        raise ValueError("A line has an unsupported pack count.")
    if total <= 0:
        raise ValueError("A line has no positive price.")
    title = " ".join(description.split())
    full = f"{title} - {pack}" if pack else title
    product = full.casefold()
    match = _VOLUME.search(pack)
    size = None
    unit = "ml"
    if re.search(r"\b(?:bottles?|labels?)\b", title, re.I):
        size, unit = Decimal(1), "each"
    elif re.search(r"\bper\s*ml\b", pack, re.I):
        size = Decimal(1)
    elif match:
        size = Decimal(match[1].replace(",", ".")) * (1 if match[2].lower() == "ml" else 1000)

    if size is not None and not 0 < size <= 1_000_000:
        raise ValueError("A line has an unsupported pack size.")
    if re.match(r"(?:vegetable glycerine|vg\b)", product):
        return Line(full, count, size, unit, total, role="vg")
    if re.match(r"(?:propylene glycol|pg\b)", product):
        return Line(full, count, size, unit, total, role="pg")
    if unit == "each" or re.search(r"\b(?:nicotine|nic)\b", product):
        return Line(full, count, size, unit, total)

    brand, name = concentrate_name(title)
    return Line(full, count, size, unit, total, brand, name)


def concentrate_name(title: str, vendor: str = "") -> tuple[str, str]:
    """Read an explicit maker marker, with the scraped vendor as a fallback."""
    prefix = re.match(rf"^({_BRAND})\s+(.+)$", title, re.I)
    suffix = re.fullmatch(rf"(.+?)\s*\(({_BRAND})\)\s*(SL|ES)?", title, re.I)
    brand, name = vendor, title if vendor else ""
    if prefix:
        brand, name = prefix[1], prefix[2]
    elif suffix:
        brand, name = suffix[2], f"{suffix[1]} {suffix[3] or ''}"
    name = re.sub(r"\s*\(flavou?r\)\s*$", "", name, flags=re.I)
    name = re.sub(r"\bconcentrate\b", "", name, flags=re.I)
    name = " ".join(name.replace("*", "").split())
    return brand.upper(), name


def parse_blck_text(text: str) -> Document:
    reference = re.search(r"Invoice No\.\s*#?([\w-]+)", text, re.I)
    dated = re.search(r"Order Date\s*(\d{2}-\d{2}-\d{4})", text, re.I)
    if not reference or not dated or not re.search(r"Blck Flavour|blcklabs\.co\.za|blck\.co\.za", text, re.I):
        raise ValueError("This PDF does not match the supported BLCK invoice layout.")
    sections = {}
    for label in ("Subtotal", "Shipping", "Vat", "Total Incl. Vat"):
        field = re.search(rf"^\s*{re.escape(label)}[ \t]+R\s*({_AMOUNT})[ \t]*$", text, re.I | re.M)
        if not field:
            raise ValueError(f"Could not read the BLCK invoice {label.lower()}.")
        sections[label] = money(field[1])
    lines = []
    for name, qty, unit_price, total in _PDF_ROW.findall(text):
        count, line_total = int(qty), money(total)
        if count <= 0 or money(unit_price) * count != line_total:
            raise ValueError("A BLCK invoice line does not reconcile with its quantity and unit price.")
        title, separator, pack = name.strip().rpartition(" - ")
        lines.append(_line(title if separator else pack, pack if separator else "", count, line_total))
    subtotal = sections["Subtotal"]
    total, delivery, vat = (sections[key] for key in ("Total Incl. Vat", "Shipping", "Vat"))
    if not lines or subtotal <= 0 or sum(line.total for line in lines) != subtotal:
        raise ValueError("The extracted BLCK lines do not reconcile with the invoice subtotal.")
    if subtotal + delivery == total:
        mode, factor = "included", Decimal(1)
    elif subtotal + delivery + vat == total:
        mode, factor = "added", (subtotal + vat) / subtotal
        # Recover the rate from a rounded document tax amount only when it reconciles.
        candidate = factor.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        if (subtotal * candidate).quantize(_CENTS, rounding=ROUND_HALF_UP) == subtotal + vat:
            factor = candidate
    else:
        raise ValueError("The BLCK invoice total does not reconcile with its VAT and shipping.")
    linked = re.search(r"SHIPPING WITH B2B ORDER\s*#?([\w-]+)", text, re.I)
    return Document(
        "BLCK", "BLCK B2B" if reference[1].upper().startswith("BB") else "BLCK B2C",
        "invoice", reference[1].upper(), datetime.strptime(dated[1], "%d-%m-%Y").date().isoformat(),
        lines, total, mode, factor, delivery, linked[1].upper() if linked else "",
    )


def parse_blck_pdf(data: bytes) -> Document:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    if not data.startswith(b"%PDF-") or len(data) > MAX_PDF_BYTES:
        raise ValueError("Upload a BLCK PDF of up to 5 MB.")
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted or len(reader.pages) > 12:
            raise ValueError("Upload an unlocked invoice of up to 12 pages.")
        raw = "\n".join(page.extract_text(extraction_mode="layout") or "" for page in reader.pages)
    except (PyPdfError, OSError, RecursionError) as exc:
        raise ValueError("This PDF could not be read.") from exc
    return parse_blck_text(raw)


def parse_flavour_mill_email(text: str, *, dated: str) -> Document:
    if len(text) > MAX_EMAIL_CHARS:
        raise ValueError("Paste a quote of up to 50,000 characters.")
    try:
        day = datetime.strptime(dated, "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise ValueError("Enter the date of The Flavour Mill quote.") from exc
    lines = []
    for name, pack, total in _EMAIL_ROW.findall(text):
        if re.fullmatch(r"\s*\d+\s*", pack):
            count = int(pack)
        else:
            quantity = re.search(r"(?:[x×]\s*)(\d+)\s*$", pack, re.I)
            count = int(quantity[1]) if quantity else 1
        if count <= 0:
            raise ValueError("A quoted pack count must be positive.")
        lines.append(_line(name, pack, count, money(total)))
    declared = re.search(r"^\s*Total\s*:\s*R\s*([\d ,.]+)\s*$", text, re.I | re.M)
    if not lines or not declared:
        raise ValueError("Paste The Flavour Mill's priced lines and the Total line.")
    total = money(declared[1])
    if sum(line.total for line in lines) != total:
        raise ValueError("The extracted lines do not add up to the quote total. Check the pasted quote.")
    return Document("The Flavour Mill", "The Flavour Mill", "quote", "", day, lines, total, "unknown")
