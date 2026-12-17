from __future__ import annotations

from typing import Any, Optional

import datetime
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import requests

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("plantas-mcp")

_TIMEOUT = 15
_HEADERS = {"User-Agent": "plantas-mcp/1.0 (Astrid, Chiloe, investigacion botanica)"}

# ---------------------------------------------------------------------------
# Helpers HTTP (todas las APIs usadas son gratuitas y no requieren API key)
# ---------------------------------------------------------------------------

_GBIF_BASE = "https://api.gbif.org/v1"
_WIKI_BASE = "https://es.wikipedia.org/api/rest_v1"
_PUBCHEM_BASE = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"
_WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
_WIKIDATA_API = "https://www.wikidata.org/w/api.php"


def _get(url: str, params: Optional[dict] = None) -> Any:
    resp = requests.get(url, params=params, headers=_HEADERS, timeout=_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


# ---------------------------------------------------------------------------
# GBIF: taxonomia y distribucion
# ---------------------------------------------------------------------------


@mcp.tool()
def search_species(query: str, limit: int = 10) -> dict[str, Any]:
    """Busca especies de plantas por nombre cientifico o comun usando GBIF.
    Devuelve nombre cientifico, taxonKey, rango taxonomico y estado nomenclatural
    para cada coincidencia. Filtra solo el reino Plantae."""
    data = _get(
        f"{_GBIF_BASE}/species/search",
        params={"q": query, "limit": limit, "highertaxonKey": 6},  # 6 = Plantae
    )
    results = [
        {
            "taxon_key": r.get("key"),
            "scientific_name": r.get("scientificName"),
            "canonical_name": r.get("canonicalName"),
            "rank": r.get("rank"),
            "family": r.get("family"),
            "genus": r.get("genus"),
            "status": r.get("taxonomicStatus"),
        }
        for r in data.get("results", [])
    ]
    return {"query": query, "n_results": len(results), "results": results}


@mcp.tool()
def species_taxonomy(scientific_name: str) -> dict[str, Any]:
    """Obtiene la clasificacion taxonomica completa (reino->especie) de una
    planta a partir de su nombre cientifico, via GBIF species/match."""
    data = _get(f"{_GBIF_BASE}/species/match", params={"name": scientific_name, "kingdom": "Plantae"})
    if data.get("matchType") == "NONE":
        raise RuntimeError(f"No se encontro coincidencia taxonomica para '{scientific_name}' en GBIF.")
    return {
        "input": scientific_name,
        "match_type": data.get("matchType"),
        "confidence": data.get("confidence"),
        "usage_key": data.get("usageKey"),
        "scientific_name": data.get("scientificName"),
        "kingdom": data.get("kingdom"),
        "phylum": data.get("phylum"),
        "class": data.get("class"),
        "order": data.get("order"),
        "family": data.get("family"),
        "genus": data.get("genus"),
        "species": data.get("species"),
        "rank": data.get("rank"),
        "status": data.get("status"),
        "synonym": data.get("synonym"),
    }


@mcp.tool()
def species_distribution(scientific_name: str, limit_countries: int = 20) -> dict[str, Any]:
    """Estima la distribucion geografica de una especie contando registros de
    ocurrencia por pais en GBIF (util para saber si es nativa/introducida en
    una region, ej. Chile)."""
    match = _get(f"{_GBIF_BASE}/species/match", params={"name": scientific_name, "kingdom": "Plantae"})
    taxon_key = match.get("usageKey")
    if not taxon_key:
        raise RuntimeError(f"No se encontro taxonKey para '{scientific_name}'.")

    facet = _get(
        f"{_GBIF_BASE}/occurrence/search",
        params={"taxonKey": taxon_key, "limit": 0, "facet": "country", "facetLimit": limit_countries},
    )
    countries = [
        {"country": c["name"], "n_occurrences": c["count"]}
        for c in facet.get("facets", [{}])[0].get("counts", [])
    ] if facet.get("facets") else []

    return {
        "scientific_name": scientific_name,
        "taxon_key": taxon_key,
        "total_occurrences": facet.get("count"),
        "top_countries": countries,
    }


# ---------------------------------------------------------------------------
# Wikipedia: descripcion enciclopedica
# ---------------------------------------------------------------------------


@mcp.tool()
def species_summary(name: str, lang: str = "es") -> dict[str, Any]:
    """Obtiene el resumen enciclopedico (estilo diccionario botanico) de una
    planta desde Wikipedia: descripcion, extracto y enlace a la pagina completa."""
    base = _WIKI_BASE if lang == "es" else f"https://{lang}.wikipedia.org/api/rest_v1"
    try:
        data = _get(f"{base}/page/summary/{name.replace(' ', '_')}")
    except requests.HTTPError as e:
        raise RuntimeError(f"No se encontro pagina de Wikipedia para '{name}' ({e}).")
    return {
        "title": data.get("title"),
        "description": data.get("description"),
        "extract": data.get("extract"),
        "url": data.get("content_urls", {}).get("desktop", {}).get("page"),
        "thumbnail": data.get("thumbnail", {}).get("source"),
    }


# ---------------------------------------------------------------------------
# PubChem: compuestos quimicos
# ---------------------------------------------------------------------------


@mcp.tool()
def compound_info(name: str) -> dict[str, Any]:
    """Busca un compuesto quimico por nombre en PubChem y devuelve sus
    propiedades principales: formula molecular, peso molecular, SMILES
    canonico, InChIKey y nombre IUPAC."""
    props = "MolecularFormula,MolecularWeight,CanonicalSMILES,InChIKey,IUPACName"
    try:
        data = _get(f"{_PUBCHEM_BASE}/compound/name/{name}/property/{props}/JSON")
    except requests.HTTPError:
        raise RuntimeError(f"No se encontro el compuesto '{name}' en PubChem.")
    props_list = data.get("PropertyTable", {}).get("Properties", [])
    if not props_list:
        raise RuntimeError(f"PubChem no devolvio propiedades para '{name}'.")
    p = props_list[0]
    return {
        "query": name,
        "cid": p.get("CID"),
        "molecular_formula": p.get("MolecularFormula"),
        "molecular_weight": p.get("MolecularWeight"),
        "canonical_smiles": p.get("CanonicalSMILES"),
        "inchi_key": p.get("InChIKey"),
        "iupac_name": p.get("IUPACName"),
    }


@mcp.tool()
def compound_synonyms(name: str, limit: int = 15) -> dict[str, Any]:
    """Lista nombres alternativos (sinonimos, nombres comerciales, CAS) de un
    compuesto quimico segun PubChem."""
    try:
        data = _get(f"{_PUBCHEM_BASE}/compound/name/{name}/synonyms/JSON")
    except requests.HTTPError:
        raise RuntimeError(f"No se encontraron sinonimos para '{name}' en PubChem.")
    info = data.get("InformationList", {}).get("Information", [{}])[0]
    synonyms = info.get("Synonym", [])[:limit]
    return {"query": name, "cid": info.get("CID"), "synonyms": synonyms}


# ---------------------------------------------------------------------------
# Wikidata: cruce planta <-> compuestos conocidos
# ---------------------------------------------------------------------------


@mcp.tool()
def species_known_compounds(scientific_name: str, limit: int = 25) -> dict[str, Any]:
    """Busca en Wikidata compuestos quimicos conocidos asociados a una especie
    de planta (propiedad 'has effect'/'significant drug interaction' e items
    enlazados como metabolito o principio activo). Cobertura parcial: depende
    de que la relacion este documentada en Wikidata."""
    query = f"""
    SELECT ?compound ?compoundLabel WHERE {{
      ?taxon wdt:P225 "{scientific_name}" .
      {{ ?taxon wdt:P527 ?compound . }}
      UNION
      {{ ?compound wdt:P703 ?taxon . }}
      ?compound wdt:P235 ?inchikey .
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "es,en". }}
    }} LIMIT {limit}
    """
    resp = requests.get(
        _WIKIDATA_SPARQL,
        params={"query": query, "format": "json"},
        headers=_HEADERS,
        timeout=60,
    )
    resp.raise_for_status()
    bindings = resp.json().get("results", {}).get("bindings", [])
    compounds = [
        {"compound": b["compoundLabel"]["value"], "wikidata_id": b["compound"]["value"].rsplit("/", 1)[-1]}
        for b in bindings
    ]
    return {"scientific_name": scientific_name, "n_compounds": len(compounds), "compounds": compounds}


# ---------------------------------------------------------------------------
# Enciclopedia: combina todo en una sola entrada
# ---------------------------------------------------------------------------


@mcp.tool()
def encyclopedia_entry(name: str) -> dict[str, Any]:
    """Genera una entrada de enciclopedia botanica completa para una planta:
    taxonomia (GBIF), descripcion (Wikipedia), distribucion geografica (GBIF)
    y compuestos quimicos conocidos (Wikidata), en un solo resultado. Usa el
    nombre cientifico para mejores resultados; tolera errores parciales de
    cualquier fuente sin fallar el conjunto completo."""
    entry: dict[str, Any] = {"query": name}

    try:
        entry["taxonomy"] = species_taxonomy(name)
        canonical = entry["taxonomy"].get("species") or name
    except Exception as e:
        entry["taxonomy"] = {"error": str(e)}
        canonical = name

    try:
        entry["summary"] = species_summary(canonical)
    except Exception as e:
        entry["summary"] = {"error": str(e)}

    try:
        entry["distribution"] = species_distribution(canonical)
    except Exception as e:
        entry["distribution"] = {"error": str(e)}

    try:
        entry["known_compounds"] = species_known_compounds(canonical)
    except Exception as e:
        entry["known_compounds"] = {"error": str(e)}

    return entry


# ---------------------------------------------------------------------------
# Identificacion por foto (Pl@ntNet, requiere API key)
# ---------------------------------------------------------------------------


def _plantnet_key() -> str:
    key = os.environ.get("PLANTNET_API_KEY", "").strip()
    path = Path.home() / ".config/plantas-mcp/plantnet.key"
    if not key and path.is_file():
        key = path.read_text().strip()
    if not key:
        raise RuntimeError(f"Falta la API key de Pl@ntNet (variable PLANTNET_API_KEY o archivo {path}).")
    return key


@mcp.tool()
def identify_plant(image_path: str, organ: str = "auto", limit: int = 5) -> dict[str, Any]:
    """Identifica una planta desde una foto local (JPG/PNG) con Pl@ntNet.
    organ: auto, leaf, flower, fruit o bark. El resultado es orientativo: no
    usarlo para decidir si una planta es comestible o medicinal."""
    path = Path(image_path).expanduser()
    if not path.is_file():
        raise RuntimeError(f"No existe la imagen: {path}")
    key = _plantnet_key()
    with path.open("rb") as f:
        try:
            resp = requests.post(
                "https://my-api.plantnet.org/v2/identify/all",
                params={"api-key": key, "lang": "es", "nb-results": limit},
                files=[("images", (path.name, f))],
                data={"organs": organ},
                headers=_HEADERS,
                timeout=60,
            )
        except requests.RequestException as e:
            # sin el texto original: la URL incluye la API key
            raise RuntimeError(f"No se pudo conectar con Pl@ntNet ({type(e).__name__}).") from None
    if resp.status_code == 404:
        return {"image": str(path), "results": [], "note": "Pl@ntNet no reconocio ninguna especie."}
    if not resp.ok:
        raise RuntimeError(f"Pl@ntNet respondio {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    results = [
        {
            "scientific_name": r["species"].get("scientificNameWithoutAuthor"),
            "common_names": r["species"].get("commonNames", []),
            "family": r["species"].get("family", {}).get("scientificNameWithoutAuthor"),
            "score": round(r.get("score", 0), 3),
        }
        for r in data.get("results", [])[:limit]
    ]
    return {"image": str(path), "results": results,
            "remaining_requests": data.get("remainingIdentificationRequests")}


# ---------------------------------------------------------------------------
# GBIF: zona, fenologia, nombres, conservacion y fotos
# ---------------------------------------------------------------------------


def _taxon_key(scientific_name: str) -> int:
    match = _get(f"{_GBIF_BASE}/species/match", params={"name": scientific_name, "kingdom": "Plantae"})
    if match.get("matchType") in (None, "NONE", "HIGHERRANK") or not match.get("usageKey"):
        raise RuntimeError(f"GBIF no encontro la especie '{scientific_name}'.")
    return match["usageKey"]


@mcp.tool()
def plants_near(lat: float = -42.48, lon: float = -73.76, radius_km: float = 10, limit: int = 20) -> dict[str, Any]:
    """Especies de plantas con mas registros en GBIF cerca de un punto
    (por defecto Castro, Chiloe). Incluye nativas e introducidas."""
    data = _get(
        f"{_GBIF_BASE}/occurrence/search",
        params={"taxonKey": 6, "geoDistance": f"{lat},{lon},{radius_km}km", "limit": 0,
                "facet": "speciesKey", "facetLimit": limit},
    )
    facets = data.get("facets") or [{}]
    species = []
    for c in facets[0].get("counts", []):
        info = _get(f"{_GBIF_BASE}/species/{c['name']}")
        species.append({"scientific_name": info.get("canonicalName"), "family": info.get("family"),
                        "n_records": c["count"]})
    return {"lat": lat, "lon": lon, "radius_km": radius_km, "species": species}


@mcp.tool()
def species_phenology(scientific_name: str, country: str = "CL") -> dict[str, Any]:
    """Registros GBIF por mes en un pais. Refleja cuando se observa la especie,
    no necesariamente cuando florece o fructifica."""
    data = _get(
        f"{_GBIF_BASE}/occurrence/search",
        params={"taxonKey": _taxon_key(scientific_name), "country": country, "limit": 0,
                "facet": "month", "facetLimit": 12},
    )
    facets = data.get("facets") or [{}]
    counts = {int(c["name"]): c["count"] for c in facets[0].get("counts", [])}
    return {"scientific_name": scientific_name, "country": country,
            "records_by_month": {m: counts.get(m, 0) for m in range(1, 13)}}


@mcp.tool()
def common_names(scientific_name: str, lang: str = "spa") -> dict[str, Any]:
    """Nombres comunes de una especie segun GBIF (lang: spa, eng, etc.)."""
    data = _get(f"{_GBIF_BASE}/species/{_taxon_key(scientific_name)}/vernacularNames", params={"limit": 200})
    names = sorted({r["vernacularName"] for r in data.get("results", []) if r.get("language") == lang})
    return {"scientific_name": scientific_name, "lang": lang, "names": names}


@mcp.tool()
def conservation_status(scientific_name: str) -> dict[str, Any]:
    """Categoria global de la Lista Roja UICN (via GBIF). No reemplaza la
    clasificacion oficial chilena (RCE)."""
    key = _taxon_key(scientific_name)
    resp = requests.get(f"{_GBIF_BASE}/species/{key}/iucnRedListCategory", headers=_HEADERS, timeout=_TIMEOUT)
    if resp.status_code in (204, 404):
        return {"scientific_name": scientific_name, "category": None, "note": "Sin evaluacion UICN en GBIF."}
    resp.raise_for_status()
    data = resp.json()
    return {"scientific_name": scientific_name, "category": data.get("category"), "code": data.get("code")}


@mcp.tool()
def species_images(scientific_name: str, limit: int = 5, country: str = "CL") -> dict[str, Any]:
    """Enlaces a fotos de registros GBIF de una especie, con su licencia."""
    data = _get(
        f"{_GBIF_BASE}/occurrence/search",
        params={"taxonKey": _taxon_key(scientific_name), "country": country,
                "mediaType": "StillImage", "limit": limit},
    )
    images = []
    for occ in data.get("results", []):
        for m in occ.get("media", []):
            if m.get("identifier"):
                images.append({"url": m["identifier"], "license": m.get("license"),
                               "author": m.get("rightsHolder")})
                break
    return {"scientific_name": scientific_name, "images": images}


# ---------------------------------------------------------------------------
# Cuaderno de campo local (SQLite)
# ---------------------------------------------------------------------------

_DB_PATH = Path.home() / ".local/share/plantas-mcp/observaciones.db"


def _db() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(_DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE IF NOT EXISTS observaciones (id INTEGER PRIMARY KEY, fecha TEXT, "
        "especie TEXT, lugar TEXT, lat REAL, lon REAL, notas TEXT, foto TEXT)"
    )
    return con


@mcp.tool()
def add_observation(species: str, place: str = "", notes: str = "", lat: Optional[float] = None,
                    lon: Optional[float] = None, photo_path: str = "", date: str = "") -> dict[str, Any]:
    """Guarda una observacion en el cuaderno de campo local (fecha AAAA-MM-DD,
    por defecto hoy)."""
    fecha = date or datetime.date.today().isoformat()
    with closing(_db()) as con, con:
        cur = con.execute(
            "INSERT INTO observaciones (fecha, especie, lugar, lat, lon, notas, foto) VALUES (?,?,?,?,?,?,?)",
            (fecha, species, place, lat, lon, notes, photo_path),
        )
    return {"id": cur.lastrowid, "date": fecha, "species": species}


@mcp.tool()
def list_observations(search: str = "", limit: int = 50) -> dict[str, Any]:
    """Lista observaciones guardadas, filtrando por especie, lugar o notas."""
    q = f"%{search}%"
    with closing(_db()) as con:
        rows = con.execute(
            "SELECT * FROM observaciones WHERE especie LIKE ? OR lugar LIKE ? OR notas LIKE ? "
            "ORDER BY fecha DESC, id DESC LIMIT ?", (q, q, q, limit),
        ).fetchall()
    return {"n": len(rows), "observations": [dict(r) for r in rows]}


if __name__ == "__main__":
    mcp.run()
