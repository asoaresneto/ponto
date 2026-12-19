import json
import threading
import urllib.parse
import urllib.request
from config import now_sp
from database import get_db

NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
NOMINATIM_USER_AGENT = "PontoEletronicoIMCELER/1.0"
NOMINATIM_TIMEOUT_SEC = 5

GEO_STATUS_LABELS = {
    "obtida": "Localização obtida via GPS",
    "nao_autorizada": "Permissão de GPS não autorizada",
    "indisponivel": "GPS indisponível no dispositivo/conexão",
    "timeout": "Tempo esgotado ao obter sinal GPS",
    "nao_informada": "Localização não informada",
}

MAPA_UF_BR = {
    "Acre": "AC",
    "Alagoas": "AL",
    "Amapá": "AP",
    "Amazonas": "AM",
    "Bahia": "BA",
    "Ceará": "CE",
    "Distrito Federal": "DF",
    "Espírito Santo": "ES",
    "Goiás": "GO",
    "Maranhão": "MA",
    "Mato Grosso": "MT",
    "Mato Grosso do Sul": "MS",
    "Minas Gerais": "MG",
    "Pará": "PA",
    "Paraíba": "PB",
    "Paraná": "PR",
    "Pernambuco": "PE",
    "Piauí": "PI",
    "Rio de Janeiro": "RJ",
    "Rio Grande do Norte": "RN",
    "Rio Grande do Sul": "RS",
    "Rondônia": "RO",
    "Roraima": "RR",
    "Santa Catarina": "SC",
    "São Paulo": "SP",
    "Sergipe": "SE",
    "Tocantins": "TO",
}

_mem_cache: dict[str, str] = {}
_cache_lock = threading.Lock()


def normalizar_geo_status(status: str | None, tem_coordenadas: bool) -> str:
    if tem_coordenadas:
        return "obtida"
    st = (status or "").strip().lower()
    if st in ("nao_autorizada", "indisponivel", "timeout", "nao_informada"):
        return st
    return "indisponivel" if st else "nao_informada"


def _extrair_uf(addr: dict) -> str:
    iso = addr.get("ISO3166-2-lvl4") or ""
    if "-" in iso:
        return iso.split("-")[-1].upper()
    estado = (addr.get("state") or "").strip()
    if len(estado) == 2:
        return estado.upper()
    return MAPA_UF_BR.get(estado, estado)


def formatar_endereco_nominatim(payload: dict, lat: float, lng: float) -> str:
    """
    Formata os detalhes de endereço retornados pelo Nominatim em padrão brasileiro legível:
    'Rua X, 123 - Bairro, Cidade/UF - CEP 00000-000'
    """
    addr = payload.get("address") or {}

    logradouro = (
        addr.get("road")
        or addr.get("pedestrian")
        or addr.get("footway")
        or addr.get("square")
        or addr.get("amenity")
        or addr.get("building")
        or ""
    ).strip()
    numero = (addr.get("house_number") or "").strip()
    bairro = (
        addr.get("suburb")
        or addr.get("neighbourhood")
        or addr.get("quarter")
        or addr.get("city_district")
        or addr.get("district")
        or ""
    ).strip()
    cidade = (
        addr.get("city")
        or addr.get("town")
        or addr.get("municipality")
        or addr.get("village")
        or addr.get("county")
        or ""
    ).strip()
    uf = _extrair_uf(addr)
    cep = (addr.get("postcode") or "").strip()

    partes = []
    if logradouro and numero:
        partes.append(f"{logradouro}, {numero}")
    elif logradouro:
        partes.append(logradouro)

    if bairro:
        if partes:
            partes[-1] = f"{partes[-1]} - {bairro}"
        else:
            partes.append(bairro)

    if cidade and uf:
        partes.append(f"{cidade}/{uf}")
    elif cidade:
        partes.append(cidade)
    elif uf:
        partes.append(uf)

    texto = ", ".join(partes)
    if cep:
        texto = f"{texto} - CEP {cep}" if texto else f"CEP {cep}"

    if texto:
        return texto

    display_name = (payload.get("display_name") or "").strip()
    if display_name:
        return display_name[:180]

    return f"Lat: {lat:.6f}, Lng: {lng:.6f}"


def geocodificar_reverso(latitude: float | None, longitude: float | None) -> str | None:
    """
    Consulta o OpenStreetMap Nominatim (gratuito) com cache em memória e MongoDB
    (grade ~11m com 4 casas decimais) e fallback seguro sem lançar exceções.
    """
    if latitude is None or longitude is None:
        return None

    try:
        lat = float(latitude)
        lng = float(longitude)
    except (TypeError, ValueError):
        return None

    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None

    fallback = f"Lat: {lat:.6f}, Lng: {lng:.6f}"
    chave_cache = f"{lat:.4f},{lng:.4f}"

    with _cache_lock:
        if chave_cache in _mem_cache:
            return _mem_cache[chave_cache]

    # Tenta ler cache persistente no MongoDB para respeitar política de uso do Nominatim
    db = None
    try:
        db = get_db()
        cached_doc = db.geo_cache.find_one({"chave": chave_cache})
        if cached_doc and cached_doc.get("endereco"):
            end_db = cached_doc["endereco"]
            with _cache_lock:
                _mem_cache[chave_cache] = end_db
            return end_db
    except Exception:
        db = None

    # Consulta HTTP ao Nominatim com timeout curto (5s)
    params = urllib.parse.urlencode(
        {
            "format": "json",
            "lat": f"{lat:.7f}",
            "lon": f"{lng:.7f}",
            "zoom": "18",
            "addressdetails": "1",
        }
    )
    url = f"{NOMINATIM_URL}?{params}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": NOMINATIM_USER_AGENT,
            "Accept": "application/json",
            "Accept-Language": "pt-BR,pt;q=0.9",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=NOMINATIM_TIMEOUT_SEC) as resp:
            if resp.status == 200:
                raw = resp.read().decode("utf-8", errors="replace")
                dados = json.loads(raw)
                if isinstance(dados, dict) and not dados.get("error"):
                    endereco = formatar_endereco_nominatim(dados, lat, lng)
                    with _cache_lock:
                        if len(_mem_cache) > 2000:
                            _mem_cache.clear()
                        _mem_cache[chave_cache] = endereco
                    if db is not None:
                        try:
                            db.geo_cache.update_one(
                                {"chave": chave_cache},
                                {
                                    "$set": {
                                        "chave": chave_cache,
                                        "lat_ref": round(lat, 4),
                                        "lng_ref": round(lng, 4),
                                        "endereco": endereco,
                                        "atualizado_em": now_sp(),
                                    }
                                },
                                upsert=True,
                            )
                        except Exception:
                            pass
                    return endereco
    except Exception:
        pass

    return fallback


def extrair_info_geo_marcacao(marcacao: dict) -> dict:
    """
    Normaliza a leitura de geolocalização tanto de documentos novos (campos no topo + subdoc)
    quanto de marcações legadas anteriores à feature.
    """
    loc = marcacao.get("localizacao") or {}
    lat = marcacao.get("latitude")
    if lat is None:
        lat = loc.get("latitude")
    lng = marcacao.get("longitude")
    if lng is None:
        lng = loc.get("longitude")
    acc = marcacao.get("accuracy")
    if acc is None:
        acc = loc.get("precisao_m")

    tem_coords = lat is not None and lng is not None
    geo_status = marcacao.get("geo_status") or ("obtida" if tem_coords else "nao_informada")
    endereco = marcacao.get("endereco_aproximado") or loc.get("endereco_aproximado")
    if not endereco and tem_coords:
        endereco = f"Lat: {float(lat):.6f}, Lng: {float(lng):.6f}"

    return {
        "tem_coords": tem_coords,
        "latitude": float(lat) if lat is not None else None,
        "longitude": float(lng) if lng is not None else None,
        "accuracy": round(float(acc), 1) if acc is not None else None,
        "geo_status": geo_status,
        "geo_status_label": GEO_STATUS_LABELS.get(geo_status, geo_status),
        "endereco_aproximado": endereco or "",
    }
