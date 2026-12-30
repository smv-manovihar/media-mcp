"""Images server: search the indexed photo library and inspect single images."""
from typing import Any, Dict, Optional

from mcp.server import MCPServer

from config.settings import load_config
from servers.access import DESTRUCTIVE, READ_ONLY, safe_path
from utils.metadata_export import export_images_metadata_to_path
from utils.vision import describe_image

mcp = MCPServer("images", title="Images", log_level="WARNING")


def _image_utils():
    """Load the vision stack on first use; importing torch takes a long time."""
    from utils import image_search_utils

    return image_search_utils


@mcp.tool(annotations=READ_ONLY)
def search_images_by_description(
    query: str,
    top_k: int = 5,
    page: int = 1,
    page_size: int = 10,
    min_score: Optional[float] = None,
):
    """
    Semantically searches indexed local images by text description using local vision model.
    Results are bounded and ranked by similarity to protect LLM context.
    Args:
    - query (str, required): Natural description of the image(s) to find.
    - top_k (int, optional): Total top candidates to query from index, max 25 (default: 5).
    - page (int, optional): Page number (default: 1).
    - page_size (int, optional): Items per page, 1-20 (default: 10).
    - min_score (float, optional): Minimum cosine similarity score threshold (0.0 to 1.0).
    Returns: Dict with 'results' (path, similarity score, metadata), 'total_found', 'has_more'.
    """
    try:
        top_k = max(1, min(int(top_k), 25))
        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 20))

        res = _image_utils().search_by_text(query, top_k=top_k, min_score=min_score)
        total_found = len(res)
        total_pages = max(1, (total_found + page_size - 1) // page_size)
        start_idx = (page - 1) * page_size
        paged_results = res[start_idx : start_idx + page_size]

        return {
            "query": query,
            "results": [
                {
                    "path": str(r["path"]),
                    "similarity": r.get("similarity"),
                    "resolution": r.get("resolution"),
                    "city": r.get("city"),
                    "country": r.get("country"),
                }
                for r in paged_results
            ],
            "page": page,
            "page_size": page_size,
            "total_found": total_found,
            "total_pages": total_pages,
            "has_more": page < total_pages,
        }
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=READ_ONLY)
def search_images_by_image(
    path: str, top_k: int = 5, page: int = 1, page_size: int = 10, min_score: Optional[float] = None
):
    """
    Finds visually similar indexed images to a reference image.
    Args:
    - path (str, required): Query image path.
    - top_k (int, optional): Total top candidates, max 25 (default: 5).
    - page (int, optional): Page number (default: 1).
    - page_size (int, optional): Items per page, 1-20 (default: 10).
    - min_score (float, optional): Minimum cosine similarity score threshold (0.0 to 1.0).
    Returns: Dict with 'results' list, 'reference_image', 'total_found', 'has_more'.
    """
    try:
        top_k = max(1, min(int(top_k), 25))
        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 20))

        res = _image_utils().search_by_image(str(safe_path(path)), top_k=top_k, min_score=min_score)
        total_found = len(res)
        total_pages = max(1, (total_found + page_size - 1) // page_size)
        start_idx = (page - 1) * page_size
        paged_results = res[start_idx : start_idx + page_size]

        return {
            "reference_image": path,
            "results": [
                {
                    "path": str(r["path"]),
                    "similarity": r.get("similarity"),
                    "resolution": r.get("resolution"),
                    "city": r.get("city"),
                    "country": r.get("country"),
                }
                for r in paged_results
            ],
            "page": page,
            "page_size": page_size,
            "total_found": total_found,
            "total_pages": total_pages,
            "has_more": page < total_pages,
        }
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=READ_ONLY)
def search_images_by_metadata(
    make: Optional[str] = None,
    model: Optional[str] = None,
    country: Optional[str] = None,
    city: Optional[str] = None,
    min_width: Optional[int] = None,
    min_height: Optional[int] = None,
    has_gps: Optional[bool] = None,
    page: int = 1,
    page_size: int = 10,
):
    """
    Searches indexed images by EXIF/metadata filters with pagination.
    Args (all optional):
    - make (str): Camera make.
    - model (str): Camera model.
    - country (str): Location country.
    - city (str): Location city.
    - min_width (int): Min image width.
    - min_height (int): Min image height.
    - has_gps (bool): Has GPS data.
    - page (int): Page number (default: 1).
    - page_size (int): Max results per page, 1-50 (default: 10).
    Returns: Dict with 'results', 'page', 'page_size', 'count', 'has_more'.
    """
    try:
        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 50))
        res = _image_utils().query_by_metadata(
            make=make,
            model=model,
            country=country,
            city=city,
            min_width=min_width,
            min_height=min_height,
            has_gps=has_gps,
            page=page,
            page_size=page_size,
        )
        return {
            "results": [str(p["path"]) for p in res],
            "page": page,
            "page_size": page_size,
            "count": len(res),
            "has_more": len(res) >= page_size,
        }
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=DESTRUCTIVE)
def export_images_metadata_csv(
    output_path: str,
    make: Optional[str] = None,
    model: Optional[str] = None,
    country: Optional[str] = None,
    city: Optional[str] = None,
    min_width: Optional[int] = None,
    min_height: Optional[int] = None,
    has_gps: Optional[bool] = None,
    limit: Optional[int] = None,
):
    """
    Exports indexed image EXIF/GPS metadata to a CSV file, with optional filters.
    Streams in chunks with an atomic write, so the full table can be exported safely.
    Args:
    - output_path (str, required): Destination CSV path (must be inside an allowed path).
    - make (str, optional): Filter by camera make (substring, case-insensitive).
    - model (str, optional): Filter by camera model.
    - country (str, optional): Filter by location country.
    - city (str, optional): Filter by location city.
    - min_width (int, optional): Min image width.
    - min_height (int, optional): Min image height.
    - has_gps (bool, optional): Only images with GPS (True) or without GPS (False).
    - limit (int, optional): Max rows to export. Omit or null for all matching rows.
    Returns: Dict with 'success', 'path', 'row_count'.
    """
    try:
        dest = safe_path(output_path)
        if dest.suffix.lower() != ".csv":
            return {"error": "output_path must end with '.csv'"}
        if limit is not None:
            limit = int(limit)
            if limit <= 0:
                return {"error": "limit must be a positive integer or omitted"}
        return export_images_metadata_to_path(
            str(dest),
            make=make,
            model=model,
            country=country,
            city=city,
            min_width=min_width,
            min_height=min_height,
            has_gps=has_gps,
            limit=limit,
        )
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=READ_ONLY)
def inspect_image(path: str, question: str = "") -> Dict[str, Any]:
    """
    Visually inspects and describes an image file on disk.
    Extracts dimensions, format, color space, camera EXIF metadata, GPS location,
    dominant color palette, and local SigLIP zero-shot semantic tags.
    Allows text-only LLMs to perceive and accurately describe image contents without raw pixels.
    Args:
    - path (str, required): Path to the image file.
    - question (str, optional): Specific question or detail to ask the vision model about
      this image (e.g. "what does the sign say?", "is there a person wearing red?").
      When empty, a general detailed description is returned.
    Returns: Dict with structured visual properties, camera telemetry, geolocation,
      semantic tags, vision_description (vision-model text or null when unavailable),
      and vision_status (always present: "ok" or an explicit reason such as
      "disabled: ...", "not_configured: ...", "no_key: ...", "query_failed: ...").
      If vision_status is not "ok", treat vision_description as missing and say so.
    """
    try:
        file_path = safe_path(path)
        if not file_path.is_file():
            return {"error": f"'{file_path.name}' is not a valid file"}

        from PIL import Image
        from math import gcd
        with Image.open(file_path) as img:
            w, h = img.size
            fmt = img.format or file_path.suffix.upper().replace(".", "")
            mode = img.mode

            d = gcd(w, h)
            simplified_ratio = f"{w // d}:{h // d}" if d > 1 and (w // d) <= 32 else f"{w/h:.2f}:1"
            orientation_desc = "landscape" if w > h else ("portrait" if h > w else "square")

            # Dominant colors
            thumb = img.convert("RGB").resize((40, 40))
            colors = thumb.getcolors(maxcolors=1600)
            dominant_colors = []
            if colors:
                sorted_colors = sorted(colors, key=lambda x: x[0], reverse=True)[:4]
                total_px = sum(c[0] for c in sorted_colors)
                for count, (r, g, b) in sorted_colors:
                    pct = int((count / total_px) * 100)
                    if r > 200 and g > 200 and b > 200:
                        c_name = "White / Light"
                    elif r < 45 and g < 45 and b < 45:
                        c_name = "Black / Dark"
                    elif r > g and r > b:
                        c_name = "Red / Warm Tones" if r > 150 and g < 100 else "Orange / Brown"
                    elif g > r and g > b:
                        c_name = "Green / Foliage"
                    elif b > r and b > g:
                        c_name = "Blue / Sky / Water"
                    elif abs(r - g) < 25 and abs(g - b) < 25:
                        c_name = "Gray / Neutral"
                    else:
                        c_name = "Mixed / Vibrant"
                    dominant_colors.append(f"{c_name} (~{pct}%)")

            # EXIF metadata
            from utils import exif_utils
            raw_exif = exif_utils.get_exif_data(file_path)
            exif_summary = {}
            if raw_exif:
                camera_meta = exif_utils.get_camera_metadata(raw_exif)
                for k, v in camera_meta.items():
                    if v:
                        exif_summary[k] = v

                gps_meta = exif_utils.get_gps_info(raw_exif)
                if gps_meta and "latitude" in gps_meta and "longitude" in gps_meta:
                    exif_summary["gps"] = {
                        "latitude": gps_meta.get("latitude"),
                        "longitude": gps_meta.get("longitude"),
                    }
                    geo = exif_utils.reverse_geocode(gps_meta["latitude"], gps_meta["longitude"])
                    if geo:
                        exif_summary["location_display_name"] = geo.get("display_name")
                        exif_summary["country"] = geo.get("country")
                        exif_summary["city"] = geo.get("city")

            # SigLIP Semantic Perception
            candidate_tags = [
                "outdoor landscape",
                "nature trees and foliage",
                "beach ocean or sea",
                "sunset or sunrise",
                "city street and architecture",
                "person or portrait",
                "screenshot of software code or browser",
                "document invoice or text receipt",
                "food beverage or dining",
                "animal pet dog or cat",
                "vehicle car or transportation",
                "diagram chart or infographic",
                "night city with lights",
                "indoor room or home interior",
            ]
            detected_tags = []
            try:
                import torch
                image_utils = _image_utils()
                proc, mod = image_utils.get_model_and_processor()
                proc_inputs = proc(
                    text=candidate_tags, images=img, padding="max_length", return_tensors="pt"
                ).to(image_utils.DEVICE)
                with torch.no_grad():
                    out = mod(**proc_inputs)
                    probs = torch.sigmoid(out.logits_per_image).cpu().squeeze().tolist()

                tag_scores = list(zip(candidate_tags, probs))
                tag_scores.sort(key=lambda x: x[1], reverse=True)
                for tag, score in tag_scores[:5]:
                    if score >= 0.15:
                        detected_tags.append(f"{tag} ({score:.2f})")
            except Exception:
                pass

        # Vision model description (optional — only when configured).
        # vision_status is ALWAYS set so the main model knows why the
        # description is missing instead of seeing a bare null.
        vision_description = None
        vision_status = "disabled: vision model is turned off in AI settings (Visual AI)"
        _cfg = load_config()
        if getattr(_cfg, "vision_enabled", False) and getattr(_cfg, "vision_model", ""):
            _desc, _status = describe_image(file_path, _cfg, question=question)
            vision_description = _desc or None
            vision_status = _status
        elif getattr(_cfg, "vision_enabled", False):
            vision_status = "not_configured: vision model name is empty in AI settings (Visual AI)"

        visual_sum = (
            f"{orientation_desc.capitalize()} {fmt} image ({w}x{h}). "
            f"Dominant palette: {', '.join(dominant_colors[:2]) if dominant_colors else 'N/A'}. "
            f"Visual tags: {', '.join([t.split(' (')[0] for t in detected_tags[:3]]) if detected_tags else 'N/A'}."
        )
        if vision_description:
            visual_sum += f" Vision description: {vision_description[:200]}{'...' if len(vision_description) > 200 else ''}"
        elif vision_status != "disabled: vision model is turned off in AI settings (Visual AI)":
            visual_sum += f" Vision model note: {vision_status}"

        return {
            "path": str(file_path),
            "filename": file_path.name,
            "format": fmt,
            "dimensions": f"{w}x{h}",
            "aspect_ratio": f"{simplified_ratio} ({orientation_desc})",
            "file_size_bytes": file_path.stat().st_size,
            "dominant_palette": dominant_colors,
            "detected_visual_concepts": detected_tags,
            "exif_metadata": exif_summary,
            "vision_description": vision_description,
            "vision_status": vision_status,
            "visual_summary": visual_sum,
        }
    except Exception as e:
        return {"error": f"Failed to inspect image: {str(e)}"}
