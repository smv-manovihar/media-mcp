"""Images server: search the indexed photo library and look into single photos and videos."""
from typing import Annotated, Any, Dict, Optional

from PIL import Image
from pydantic import Field

from config.settings import load_config
from servers import changes
from servers.access import DESTRUCTIVE, READ_ONLY, Server, safe_path, shown
from servers.inputs import (
    CameraMake,
    CameraModel,
    City,
    Country,
    HasGps,
    MinHeight,
    MinScore,
    MinWidth,
    Page,
    TopK,
)
from utils.media_info import get_media_details, photo_metadata
from utils.metadata_export import export_images_metadata_to_path
from utils.vision import describe_image

mcp = Server("images", title="Images", log_level="WARNING")


InFolder = Annotated[Optional[str], Field(description="Only photos in this folder")]


def _folder(path: Optional[str]) -> Optional[str]:
    return str(safe_path(path, reading=True)) if path else None


def _image_utils():
    """Load the vision stack on first use; importing torch takes a long time."""
    from utils import image_search_utils

    return image_search_utils


@mcp.tool(annotations=READ_ONLY)
def search_images_by_description(
    query: Annotated[str, Field(description="What the photo shows, in plain words")],
    top_k: TopK = 5,
    page: Page = 1,
    page_size: Annotated[int, Field(description="Results per page, 1-20")] = 10,
    min_score: MinScore = None,
    folder: InFolder = None,
):
    """Find indexed photos by what they show, best match first."""
    try:
        top_k = max(1, min(int(top_k), 25))
        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 20))

        res = _image_utils().search_by_text(query, top_k=top_k, min_score=min_score, folder=_folder(folder))
        total_found = len(res)
        total_pages = max(1, (total_found + page_size - 1) // page_size)
        start_idx = (page - 1) * page_size
        paged_results = res[start_idx : start_idx + page_size]

        return {
            "query": query,
            "results": [
                {
                    "path": shown(r["path"]),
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
    path: Annotated[str, Field(description="Photo to compare with")],
    top_k: TopK = 5,
    page: Page = 1,
    page_size: Annotated[int, Field(description="Results per page, 1-20")] = 10,
    min_score: MinScore = None,
    folder: InFolder = None,
):
    """Find indexed photos that look like a given one, best match first."""
    try:
        top_k = max(1, min(int(top_k), 25))
        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 20))

        res = _image_utils().search_by_image(str(safe_path(path, reading=True)), top_k=top_k, min_score=min_score, folder=_folder(folder))
        total_found = len(res)
        total_pages = max(1, (total_found + page_size - 1) // page_size)
        start_idx = (page - 1) * page_size
        paged_results = res[start_idx : start_idx + page_size]

        return {
            "reference_image": shown(path),
            "results": [
                {
                    "path": shown(r["path"]),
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
    make: CameraMake = None,
    model: CameraModel = None,
    country: Country = None,
    city: City = None,
    min_width: MinWidth = None,
    min_height: MinHeight = None,
    has_gps: HasGps = None,
    page: Page = 1,
    page_size: Annotated[int, Field(description="Results per page, 1-50")] = 10,
    folder: InFolder = None,
):
    """Find indexed photos by camera, place or size. Photos must match everything you set."""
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
            folder=_folder(folder),
            page=page,
            page_size=page_size,
        )
        return {
            "results": [shown(p["path"]) for p in res],
            "page": page,
            "page_size": page_size,
            "count": len(res),
            "has_more": len(res) >= page_size,
        }
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=DESTRUCTIVE)
def export_images_metadata_csv(
    output_path: Annotated[str, Field(description="Where to save it, ending in .csv")],
    make: CameraMake = None,
    model: CameraModel = None,
    country: Country = None,
    city: City = None,
    min_width: MinWidth = None,
    min_height: MinHeight = None,
    has_gps: HasGps = None,
    limit: Annotated[Optional[int], Field(description="Most rows to export; leave out for all")] = None,
):
    """Save the camera, date, size and location details of indexed photos as a CSV file. Can be limited to photos that match everything you set."""
    try:
        dest = safe_path(output_path)
        if dest.suffix.lower() != ".csv":
            return {"error": "output_path must end with '.csv'"}
        if limit is not None:
            limit = int(limit)
            if limit <= 0:
                return {"error": "limit must be a positive integer or omitted"}
        existed = dest.exists()
        result = export_images_metadata_to_path(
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
        if result.get("success"):
            changes.note("write" if existed else "create", dest)
        return {**result, "path": shown(dest)} if result.get("success") else result
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=READ_ONLY)
def get_media_info(path: str) -> Dict[str, Any]:
    """
    Get the details of a photo, video or sound file: format, size, date, camera and location,
    plus length, resolution, frame rate and codecs. Leaves out what the file doesn't say.
    Does not look at the content, so it can't say what a photo or video shows.
    """
    try:
        file_path = safe_path(path, reading=True)
        if not file_path.is_file():
            return {"error": f"'{file_path.name}' is not a valid file"}
        return get_media_details(file_path)
    except Exception as e:
        return {"error": f"Failed to read media details: {str(e)}"}


@mcp.tool(annotations=READ_ONLY)
def inspect_image(
    path: str,
    question: Annotated[str, Field(description="What to find out, e.g. 'what does the sign say?'. Leave out for a general description")] = "",
) -> Dict[str, Any]:
    """
    Look at a photo and describe it, with its colours, likely subjects, camera and location.
    'vision_description' has the description. If 'vision_status' isn't "ok", there is none:
    tell the user the reason it gives.
    """
    try:
        file_path = safe_path(path, reading=True)
        if not file_path.is_file():
            return {"error": f"'{file_path.name}' is not a valid file"}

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

            exif_summary = photo_metadata(file_path)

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
            "path": shown(file_path),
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
