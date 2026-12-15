"""Read-only WooCommerce BLCK adapter. No database writes or legacy ID guesses."""
from __future__ import annotations
from decimal import Decimal
from html import unescape
import re
from urllib.parse import urlsplit

from config.catalogue_identity import canonical_item

ORIGIN = "https://blckflavour.co.za"
STORE_API = ORIGIN + "/wp-json/wc/store/v1/products"

def _text(value):
    return " ".join(unescape(str(value or "")).split())

def _id(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Invalid WooCommerce ID")
    return value

def _price(row):
    p = row.get("prices") or {}
    if p.get("currency_code") != "ZAR" or p.get("currency_minor_unit") != 2:
        raise ValueError("Unexpected currency or minor unit")
    raw = p.get("price")
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]+", raw):
        raise ValueError("Invalid price in minor units")
    return Decimal(raw) / 100

def _url(row):
    url = row.get("permalink") or ""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in {"blckflavour.co.za","www.blckflavour.co.za"}:
        raise ValueError("Unexpected product link")
    return url

def _available(row):
    flags = [row.get(k) for k in ("is_in_stock","is_purchasable","is_on_backorder")]
    if any(type(v) is not bool for v in flags):
        raise ValueError("Missing stock/purchasability flags")
    return flags[0] and flags[1] and not flags[2]

def concentrate_identity(brand, title):
    """Remove known retailer decorations without collapsing formulation versions."""
    from config.canonical_library_brands import canonical_library_brand
    name = re.sub(r"[\s*^\u2013\u2014]+$", "", _text(title))
    # Strip a manufacturer suffix only when it agrees with the structured brand.
    # A trailing SL/ES belongs to Capella's product line, not the flavour name.
    suffix = re.search(r"\s*\(([^()]*)\)\s*(SL|ES)?$", name, re.I)
    if suffix:
        label = suffix.group(1)
        series = (suffix.group(2) or "").upper()
        actual = canonical_library_brand(brand, "")
        stated = canonical_library_brand(label, "")
        cap_labels = {"CAP", "CAP (SL)", "CAP (ES)"}
        # BLCK-only paired labels observed in the migrated WooCommerce feed.
        # Do not make these short, ambiguous abbreviations global aliases.
        paired_aliases = {("SA", "SSA/SUPA"): "SSA",
                          ("SA", "S/SUPA"): "SSA",
                          ("MOL", "MB"): "MOL",
                          ("LCLC", "LCL"): "LCL"}
        paired = paired_aliases.get((_text(brand).upper(), _text(label).upper()))
        if paired:
            actual = stated = brand = paired
        same = actual == stated or (actual in cap_labels and stated in cap_labels)
        if same:
            if actual in cap_labels:
                lines = {v for v in (actual, stated, f"CAP ({series})" if series else "CAP") if v != "CAP"}
                if len(lines) > 1:
                    raise ValueError("Conflicting Capella product lines")
                brand = next(iter(lines)) if lines else actual
            elif series:
                raise ValueError("Unexpected product line marker")
            name = name[:suffix.start()].rstrip()
        elif re.search(r"\bconcentrate\s*\**\s*$", name[:suffix.start()], re.I):
            raise ValueError("Manufacturer suffix conflicts with structured brand")
    name = re.sub(r"\s+Concentrate[\s*^]*$", "", name, flags=re.I).strip()
    return canonical_item(brand, name, "Flavor")


def explicit_volumes(text):
    """Recognize explicitly stated volumes; never infer from shipping weight."""
    return {Decimal(m.group(1)) * (1 if m.group(2).lower()=="ml" else 1000)
            for m in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(ml|litre|liter|l)\b(?!\s*/)", _text(text), re.I)}


def simple_pack_volume(parent):
    """Woo simple products may declare their single size as a non-variation attribute."""
    sizes = explicit_volumes(parent.get("name"))
    for attr in parent.get("attributes") or []:
        if attr.get("has_variations") is not False:
            continue
        label = _text(attr.get("name")).casefold()
        if label not in {"title","size","volume","pack size"}:
            continue
        for term in attr.get("terms") or []:
            sizes.update(explicit_volumes(term.get("name")))
    if len(sizes) != 1 or min(sizes) <= 0:
        raise ValueError("Pack size needs explicit volumetric verification")
    return next(iter(sizes))


def normalize_concentrate(parent, variants):
    """Normalize one explicitly classified concentrate. Fail closed on ambiguous data.

    External identifiers stay in the WooCommerce namespace. SKU is metadata only.
    Prices use Decimal to avoid rounding drift. Only explicit volumetric pack sizes
    are accepted at this stage; non-volumetric or ambiguous products need review.
    """
    pid = _id(parent.get("id"))
    if parent.get("type") not in {"simple","variable"}:
        raise ValueError("Unsupported parent product type")
    categories = {c.get("slug") for c in parent.get("categories", [])}
    if "flavour-concentrate" not in categories:
        raise ValueError("Not explicitly classified as a flavour concentrate")
    brands = {_text(b.get("name")) for b in parent.get("brands", []) if _text(b.get("name"))}
    if len(brands) != 1:
        raise ValueError("Missing or ambiguous manufacturer")
    brand = next(iter(brands))
    title = _text(parent.get("name"))
    if not title:
        raise ValueError("Missing product name")
    brand, name, identity = concentrate_identity(brand, title)
    if not identity:
        raise ValueError("Missing canonical flavour identity")
    product_url = _url(parent)
    declared = parent.get("variations") or []
    if parent["type"] == "variable":
        expected = {}
        for d in declared:
            vid = _id(d.get("id"))
            if vid in expected:
                raise ValueError("Duplicate declared variant")
            values = [_text(a.get("value")) for a in d.get("attributes", [])]
            if not values or any(not v for v in values):
                raise ValueError("Missing variant options")
            expected[vid] = values
        actual = [_id(v.get("id")) for v in variants]
        if not expected or len(actual) != len(set(actual)) or set(actual) != set(expected):
            raise ValueError("Variant set differs from parent declaration")
        rows = [(v,expected[v["id"]]) for v in variants]
    else:
        if declared or variants:
            raise ValueError("Unexpected variations for simple product")
        rows = [(parent,[])]
    packs = []
    for row,options in rows:
        vid = _id(row.get("id"))
        if parent["type"] == "variable":
            if row.get("type") != "variation" or row.get("parent") != pid:
                raise ValueError("Variation belongs to another parent")
            # Parent supplies manufacturer and identity; row supplies pack price.
            if _text(row.get("name")).casefold() != title.casefold():
                raise ValueError("Variant name differs from parent")
            label = _text(row.get("variation"))
            if not label or any(o.casefold() not in label.casefold() for o in options):
                raise ValueError("Variant label differs from declared options")
        else:
            label = title
        if parent["type"] == "simple":
            volume = simple_pack_volume(parent)
        else:
            sizes = explicit_volumes(" ".join(options))
            if len(sizes) != 1 or min(sizes) <= 0:
                raise ValueError("Pack size needs explicit volumetric verification")
            volume = next(iter(sizes))
        price = _price(row)
        packs.append({
            "source_product_id":f"woo:{pid}", "source_variant_id":f"woo:{vid}",
            "sku":_text(row.get("sku")), "variant_title":label,
            "pack_volume_ml":volume, "pack_price":price, "price_per_ml":price/volume,
            "available":_available(row), "product_url":_url(row),
        })
    if len({v["pack_volume_ml"] for v in packs}) != len(packs):
        raise ValueError("Multiple variants with the same size need manual review")
    return {"source":"BLCK","platform":"woocommerce","source_product_id":f"woo:{pid}",
            "brand":brand,"name":name,"identity":identity,"product_url":product_url,
            "parent_sku":_text(parent.get("sku")),"variants":sorted(packs,key=lambda v:v["pack_volume_ml"])}


def fetch_collection(session, *, variations=False, per_page=100, max_pages=100, delay_s=1.0, deadline=None, on_page=None):
    """Fetch complete collection with stable ordering, bounded pagination and no writes."""
    from time import sleep, monotonic
    from math import ceil
    if not 1 <= per_page <= 100 or max_pages < 1:
        raise ValueError("Invalid pagination configuration")
    seen = set()
    records = []
    expected = None
    previous_id = 0
    for page in range(1,max_pages+1):
        params = {"per_page":per_page,"page":page,"orderby":"id","order":"asc"}
        if variations:
            params["type"] = "variation"
        if page > 1:
            sleep(max(0,delay_s))
        timeout=45
        if deadline is not None:
            remaining=deadline-monotonic()
            if remaining <= 0:
                raise ValueError("Catalogue retrieval exceeded time budget; no writes")
            timeout=min(timeout,remaining)
        response = session.get(STORE_API,params=params,timeout=timeout,
            headers={"User-Agent":"TheVapeWorkshop-Catalogue/1.0 (+https://thevapeworkshop.com/)"})
        response.raise_for_status()
        if deadline is not None and monotonic() >= deadline:
            raise ValueError("Catalogue retrieval exceeded time budget; no writes")
        target = urlsplit(response.url)
        if target.scheme != "https" or target.hostname not in {"blckflavour.co.za","www.blckflavour.co.za"}:
            raise ValueError("Unexpected catalogue redirect")
        if "application/json" not in response.headers.get("Content-Type","").lower():
            raise ValueError("Catalogue returned non-JSON content")
        total = int(response.headers["X-WP-Total"])
        pages = int(response.headers["X-WP-TotalPages"])
        if total <= 0 or pages != ceil(total/per_page) or pages > max_pages:
            raise ValueError("Unexpected catalogue size or pagination cap")
        if expected is None:
            expected = (total,pages)
        elif expected != (total,pages):
            raise ValueError("Catalogue counts changed during retrieval")
        batch = response.json()
        if not isinstance(batch,list) or len(batch) != min(per_page,total-(page-1)*per_page):
            raise ValueError("Incomplete catalogue page")
        for row in batch:
            if not isinstance(row,dict):
                raise ValueError("Invalid catalogue row")
            ident = _id(row.get("id"))
            if ident in seen or ident <= previous_id:
                raise ValueError("Duplicate ID or unstable catalogue ordering")
            if variations != (row.get("type") == "variation"):
                raise ValueError("Unexpected product type in collection")
            seen.add(ident)
            previous_id = ident
            records.append(row)
        if on_page:
            on_page({'stage':'download_variations' if variations else 'download_parents',
                     'page':page,'pages':pages,'records':len(records),'total':total})
        if page == pages:
            if len(records) != total:
                raise ValueError("Catalogue record count mismatch")
            return records
    raise ValueError("Catalogue page cap reached")


def audit_identity_key(key):
    """Explicit retailer naming corrections; no fuzzy identity matches."""
    import json
    if not key:
        return key
    parts = json.loads(key)
    if parts[0] == "Flavor":
        aliases = {
            ("fa","black currant"):"blackcurrant",
            ("fa","passion fruit"):"passionfruit",
            ("wf","sour ball candy concentrate sc"):"sour ball candy sc",
            ("mol","dark blackberrry"):"dark blackberry",
        }
        corrected = aliases.get(tuple(parts[1:]))
        if corrected:
            parts[2] = corrected
            return json.dumps(parts,separators=(",",":"))
    return key


def build_concentrate_report(parents, variations, db, *, include_plan=False):
    """Assess the public feed against local identities, not Shopify IDs.

    Invalid, conflicting and non-concentrate records are not written or guessed.
    This is a diagnostic, not an import authorization.
    """
    from collections import Counter, defaultdict
    from config.catalogue_identity import reference_identity_index
    parent_ids = {_id(p.get("id")) for p in parents}
    if len(parent_ids) != len(parents):
        raise ValueError("Duplicate parent ID")
    groups = defaultdict(list)
    seen = set()
    orphan_variants = []
    for v in variations:
        ident = _id(v.get("id"))
        if ident in seen or ident in parent_ids:
            raise ValueError("Duplicate or colliding WooCommerce ID")
        seen.add(ident)
        pid = _id(v.get("parent"))
        if pid not in parent_ids:
            orphan_variants.append(ident)
        groups[pid].append(v)
    parsed = []
    rejected = []
    excluded = Counter()
    for p in parents:
        categories = {c.get("slug") for c in p.get("categories", [])}
        if "flavour-concentrate" not in categories:
            excluded.update(categories or {"(uncategorized)"})
            continue
        try:
            parsed.append(normalize_concentrate(p,groups[p["id"]]))
        except (ValueError,TypeError,KeyError) as exc:
            rejected.append({"product_id":p["id"],"name":p.get("name"),"reason":str(exc),
                             "structured_brands":sorted({_text(b.get("name")) for b in p.get("brands",[])}),
                             "title_suffix":(re.search(r"\(([^()]*)\)\s*(?:SL|ES)?[\s*^]*$",_text(p.get("name")),re.I).group(1)
                                             if re.search(r"\(([^()]*)\)\s*(?:SL|ES)?[\s*^]*$",_text(p.get("name")),re.I) else "")})
    incoming = Counter(audit_identity_key(p["identity"]) for p in parsed)
    old = reference_identity_index(db)
    indexed_targets = defaultdict(set)
    for key, ref in old.items():
        indexed_targets[audit_identity_key(key)].add(ref)
    all_keys = set()
    old_blck = set()
    old_blck_by_category = defaultdict(set)
    legacy_alias_brand_counts = Counter()
    legacy_brand_examples = defaultdict(list)
    legacy_aliases = {"SA":"SSA", "SSA/SUPA":"SSA", "LCLC":"LCL", "MB":"MOL"}
    alias_rows = defaultdict(list)
    alias_keys_by_ref = {}
    active_rows = defaultdict(list)
    same_brand_rows = defaultdict(list)
    for row in db.execute("SELECT id,brand,name,category,source,active FROM flavor_reference"):
        row_brand = _text(row["brand"]).upper()
        display_row = {"id":row["id"],"brand":row["brand"],"name":row["name"],"source":row["source"],
                       "active":row["active"] is None or bool(row["active"])}
        if row["source"] == "BLCK" and row_brand in legacy_aliases:
            # Old BLCK records retain retailer suffixes in their names.
            # Apply the supplier parser to those names, then the verified brand
            # alias. Preserve category and never reinterpret unrelated sources.
            if _text(row["category"]).casefold() in {"flavor","flavour"}:
                try:
                    _, clean, _ = concentrate_identity(row["brand"], row["name"])
                    alias_key = audit_identity_key(canonical_item(
                        legacy_aliases[row_brand],clean,row["category"])[2])
                except ValueError:
                    alias_key = None
                if alias_key:
                    alias_rows[alias_key].append(display_row)
                    alias_keys_by_ref[row["id"]] = alias_key
            if len(legacy_brand_examples[row_brand]) < 6:
                legacy_brand_examples[row_brand].append({**display_row,"category":row["category"]})
        canon_brand, _, canon_key = canonical_item(row["brand"],row["name"],row["category"])
        if canon_key and display_row["active"]:
            active_rows[audit_identity_key(canon_key)].append(display_row)
        if _text(row["category"]).casefold() in {"flavor","flavour"}:
            same_brand_rows[canon_brand].append(display_row)
        # Include legacy labels in suggestions even if their source is not BLCK.
        if row_brand in legacy_aliases:
            same_brand_rows[legacy_aliases[row_brand]].append(display_row)
        key = audit_identity_key(canonical_item(row["brand"],row["name"],row["category"])[2])
        if _text(row["brand"]).upper() in {"SA","SSA/SUPA","SSA","MOL","MB","LCL","LCLC","BLCK"}:
            if _text(row["category"]).casefold() in {"flavor","flavour"}:
                legacy_alias_brand_counts[_text(row["brand"])] += 1
        if key:
            all_keys.add(key)
            if row["source"] == "BLCK":
                old_blck.add(key)
                old_blck_by_category[str(row["category"] or "(unspecified)")].add(key)
    # The public library is flavours, not flavor_reference. Old reference rows
    # may remain active for recipe history even after their catalogue entries
    # were merged. Resolve only using a unique visible catalogue identity;
    # never choose between multiple visible catalogue entries.
    catalogue_targets = defaultdict(set)
    visible_links = defaultdict(set)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='flavours'").fetchone():
        for row in db.execute("""SELECT id,brand,canonical_name,category,source_flavor_ref_id
             FROM flavours WHERE COALESCE(merged_into_flavour_id,0)=0
             AND COALESCE(is_hidden,0)=0 AND COALESCE(is_invalid,0)=0
             AND LOWER(COALESCE(moderation_status,'active'))='active'"""):
            ref = row["source_flavor_ref_id"]
            key = audit_identity_key(canonical_item(row["brand"],row["canonical_name"],row["category"])[2])
            if key and ref:
                catalogue_targets[key].add((row["id"],ref))
                visible_links[ref].add(row["id"])
                # Only accept an alias for a visible entry if its own
                # legacy label and cleaned name agree with its reference.
                legacy_brand = _text(row["brand"]).upper()
                if ref in alias_keys_by_ref and legacy_brand in legacy_aliases:
                    try:
                        _, clean, _ = concentrate_identity(row["brand"],row["canonical_name"])
                        alias_key = audit_identity_key(canonical_item(
                            legacy_aliases[legacy_brand],clean,row["category"])[2])
                    except ValueError:
                        alias_key = None
                    if alias_key == alias_keys_by_ref[ref]:
                        catalogue_targets[alias_key].add((row["id"],ref))
    matches, candidates, conflicts, alias_matches = [], [], [], []
    catalogue_resolutions = []
    raw_reference_conflicts = 0
    conflict_details = []
    matched_target_ids = set()
    write_plan = []
    for product in parsed:
        key = audit_identity_key(product["identity"])
        legacy = alias_rows.get(key, [])
        targets = {r["id"] for r in active_rows.get(key, [])}
        targets.update(indexed_targets.get(key,set()))
        targets.update(r["id"] for r in legacy if r["active"])
        # Never silently choose one of two competing records, or revive an
        # inactive alias. Existing merge redirects are honored by the index.
        reason = None
        if incoming[key] > 1:
            reason = "Multiple incoming products share one identity"
        elif len(targets) > 1:
            raw_reference_conflicts += 1
            catalogue = catalogue_targets.get(key,set())
            linked = set().union(*(visible_links.get(r,set()) for r in targets))
            if len(catalogue) == 1:
                catalogue_id, ref_id = next(iter(catalogue))
                if ref_id in targets and linked == {catalogue_id}:
                    catalogue_resolutions.append({
                        "product_id":product["source_product_id"],"brand":product["brand"],
                        "name":product["name"],"catalogue_id":catalogue_id,
                        "reference_id":ref_id,"other_reference_ids":sorted(targets-{ref_id})})
                    targets = {ref_id}
                else:
                    reason = "Competing reference links require review"
            else:
                reason = "Multiple existing active reference IDs"
        elif not targets and (key in all_keys or legacy):
            reason = "Only inactive or unresolved existing references"
        if reason:
            conflicts.append(product)
            conflict_details.append({"product_id":product["source_product_id"],"name":product["name"],
                                     "brand":product["brand"],"reason":reason,
                                     "reference_ids":sorted(targets),
                                     "legacy_references":legacy})
        elif targets:
            matched_target_ids.update(targets)
            if include_plan:
                write_plan.append({**product, 'reference_id':next(iter(targets))})
            if not any(r["id"] in targets for r in legacy):
                matches.append(product)
            else:
                # This is a proposed reuse of a legacy ID, not a DB rename.
                alias_matches.append({"product_id":product["source_product_id"],"brand":product["brand"],
                                      "name":product["name"],"reference":
                                      next(r for r in legacy if r["id"] in targets)})
        else:
            candidates.append(product)
    from difflib import SequenceMatcher
    from config.canonical_library_brands import normalize_flavor_identity_name
    candidate_review = []
    for product in candidates:
        name_key = normalize_flavor_identity_name(product["name"])
        scored = []
        for row in same_brand_rows.get(product["brand"], []):
            other = normalize_flavor_identity_name(row["name"])
            score = SequenceMatcher(None,name_key,other).ratio()
            if score >= .70:
                scored.append((score,row))
        scored.sort(key=lambda pair:(-pair[0],pair[1]["id"]))
        candidate_review.append({"product_id":product["source_product_id"],"brand":product["brand"],
                                 "name":product["name"],
                                 "similar_existing":[{**r,"similarity":round(score,3)}
                                                     for score,r in scored[:3]]})
    # Count missing old identities by actual reference ID coverage; an alias
    # match covers the original legacy key without renaming it.
    covered_legacy_keys = {audit_identity_key(canonical_item(r["brand"],r["name"],r["category"])[2])
                           for r in db.execute("SELECT id,brand,name,category FROM flavor_reference WHERE source='BLCK'")
                           if r["id"] in matched_target_ids}
    covered_legacy_keys.update(incoming)
    def display(p):
        return {"product_id":p["source_product_id"],"brand":p["brand"],"name":p["name"],
                "variant_count":len(p["variants"])}
    return {"parent_records":len(parents),"variation_records":len(variations),
            "orphan_variation_count":len(orphan_variants),"orphan_variation_sample":orphan_variants[:30],
            "concentrates_parsed":len(parsed),"concentrates_rejected":len(rejected),
            "matched_existing":len(matches)+len(alias_matches),"direct_matches":len(matches),
            "legacy_alias_matches":len(alias_matches),"legacy_alias_match_details":alias_matches,
            "raw_reference_conflicts":raw_reference_conflicts,
            "resolved_by_visible_catalogue":len(catalogue_resolutions),
            "catalogue_resolution_details":catalogue_resolutions,
            "potential_new_flavours":len(candidates),"candidate_review":candidate_review,
            "identity_conflict_details":conflict_details,
            "ambiguous_concentrates":len(conflicts),
            "legacy_blck_identities_not_in_parsed_feed":len(old_blck-covered_legacy_keys),
            "legacy_missing_by_category":{k:len(v-covered_legacy_keys) for k,v in sorted(old_blck_by_category.items()) if v-covered_legacy_keys},
            "existing_alias_brand_counts":dict(sorted(legacy_alias_brand_counts.items())),
            "legacy_brand_examples":dict(legacy_brand_examples),
            "rejected":rejected,"potential_new_sample":[display(p) for p in candidates[:30]],
            "ambiguous_sample":[display(p) for p in conflicts[:30]],
            "excluded_category_counts":dict(excluded),
            **({"write_plan":write_plan} if include_plan else {}),
            "note":"Read-only diagnosis; missing supplier records are not deletions, and candidate additions need review."}
