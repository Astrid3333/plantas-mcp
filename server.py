from __future__ import annotations

from typing import Any, Optional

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
      ?compound wdt:P31/wdt:P279* wd:Q11173 .
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "es,en". }}
    }} LIMIT {limit}
    """
    resp = requests.get(
        _WIKIDATA_SPARQL,
        params={"query": query, "format": "json"},
        headers=_HEADERS,
        timeout=_TIMEOUT,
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
        canonical = entry["taxonomy"].get("scientific_name", name)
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


if __name__ == "__main__":
    mcp.run()
