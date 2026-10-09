#!/usr/bin/env python3
"""Inventory and run resumable RunningHub apparel product-replacement jobs."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import mimetypes
import os
import re
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, OSError):
        pass

try:
    import requests
except ImportError as exc:  # pragma: no cover - dependency check
    raise SystemExit("缺少 requests：请先安装 requests。") from exc


BASE_URL = "https://www.runninghub.ai/openapi/v2"
UPLOAD_URL = f"{BASE_URL}/media/upload/binary"
QUERY_URL = f"{BASE_URL}/query"
PRODUCT_PROMPT_TEMPLATE = (
    "Dress the model from Image 1 in the {product} shown in Image 2. "
    "Accurately replicate the fit and drape of the {product_reference} as seen in Image 2, "
    "allowing the model's physique to be altered to match that look."
)
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
TERMINAL_STATUSES = {"accepted", "rejected"}
TRANSIENT_HTTP = {408, 409, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}

MODELS: dict[str, dict[str, Any]] = {
    "gpt-image-2/image-to-image/stable": {
        "endpoint": "rhart-image-g-2-official/image-to-image",
        "max_images": 10,
        "quality": True,
        "advanced": False,
    },
    "gpt-image-2.5/sunburst/image-to-image/stable-token": {
        "endpoint": "rhart-image-g-2.5-official-token/sunburst/edit",
        "max_images": 16,
        "quality": True,
        "advanced": True,
    },
    "gpt-image-2.5/flare/image-to-image/stable-token": {
        "endpoint": "rhart-image-g-2.5-official-token/flare/edit",
        "max_images": 16,
        "quality": True,
        "advanced": True,
    },
    "nano-banana-2/image-to-image/stable": {
        "endpoint": "rhart-image-n-g31-flash-official/image-to-image",
        "max_images": 14,
        "quality": False,
        "advanced": False,
    },
    "nano-banana-pro/edit/stable": {
        "endpoint": "rhart-image-n-pro-official/edit",
        "max_images": 10,
        "quality": False,
        "advanced": False,
    },
}


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def safe_console_print(value: Any, *, file: Any = sys.stdout) -> None:
    """Print without letting a narrow Windows code page interrupt state updates."""
    text = str(value)
    try:
        print(text, file=file, flush=True)
    except UnicodeEncodeError:
        encoding = getattr(file, "encoding", None) or "utf-8"
        escaped = text.encode(encoding, errors="backslashreplace").decode(encoding)
        print(escaped, file=file, flush=True)


def print_json(value: Any) -> None:
    safe_console_print(json.dumps(value, ensure_ascii=False, indent=2))


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def safe_url(value: str) -> str:
    if value.startswith("data:"):
        media_type = value[5:].split(";", 1)[0] or "application/octet-stream"
        return f"[DATA_URI:{media_type}:OMITTED]"
    try:
        parts = urlsplit(value)
        if parts.scheme in {"http", "https"}:
            return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except Exception:
        pass
    return value


def sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in {"authorization", "apikey", "api_key", "token"}:
                clean[key] = "[REDACTED]"
            elif str(key).lower() in {"imageurls", "results"}:
                if isinstance(item, list):
                    clean[key] = [safe_url(str(x.get("url", x))) if isinstance(x, dict) else safe_url(str(x)) for x in item]
                else:
                    clean[key] = sanitize(item)
            else:
                clean[key] = sanitize(item)
        return clean
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        return safe_url(value)
    return value


class JsonlLogger:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: str, **fields: Any) -> None:
        record = {"time": now_iso(), "event": event, **sanitize(fields)}
        line = json.dumps(record, ensure_ascii=False)
        with self.lock:
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")
        job = fields.get("job_id", "-")
        status = fields.get("status") or fields.get("message") or ""
        safe_console_print(f"[{record['time']}] {event} job={job} {status}")


def read_text_optional(path: Path) -> str:
    if not path.is_file():
        return ""
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return path.read_text(encoding=encoding).strip()
        except UnicodeDecodeError:
            continue
    raise ValueError(f"无法解码文本文件：{path}")


def compose_product_prompt(
    product: str,
    product_reference: str | None = None,
    extra_instructions: list[str] | None = None,
) -> str:
    product_name = str(product).strip().strip("{} ")
    if not product_name:
        raise ValueError("product 不能为空")
    reference_name = str(product_reference or product_name).strip().strip("{} ")
    if not reference_name:
        raise ValueError("product_reference 不能为空")
    prompt = PRODUCT_PROMPT_TEMPLATE.format(
        product=product_name,
        product_reference=reference_name,
    )
    additions = [str(item).strip() for item in (extra_instructions or []) if str(item).strip()]
    return " ".join([prompt, *additions])


def direct_images(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(
        (p.resolve() for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS),
        key=lambda p: p.name.casefold(),
    )


def derive_spu(sku: str) -> str:
    return sku.split("-", 1)[0].strip()


def normalize_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value)).strip()
    return str(value).strip()


def _read_xlsx(path: Path, sheet_name: str) -> list[dict[str, str]]:
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("读取 xlsx/xlsm 需要 openpyxl。") from exc
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    if sheet_name not in workbook.sheetnames:
        raise ValueError(f"工作簿没有子表 {sheet_name!r}；现有：{workbook.sheetnames}")
    sheet = workbook[sheet_name]
    values = sheet.iter_rows(values_only=True)
    rows = list(values)
    workbook.close()
    return rows_to_dicts(rows)


def _read_xls(path: Path, sheet_name: str) -> list[dict[str, str]]:
    try:
        import xlrd
    except ImportError as exc:
        raise RuntimeError("读取旧版 .xls 需要 xlrd；请安装 xlrd 或另存为 .xlsx。") from exc
    workbook = xlrd.open_workbook(str(path), on_demand=True)
    if sheet_name not in workbook.sheet_names():
        raise ValueError(f"工作簿没有子表 {sheet_name!r}；现有：{workbook.sheet_names()}")
    sheet = workbook.sheet_by_name(sheet_name)
    rows = [[sheet.cell_value(r, c) for c in range(sheet.ncols)] for r in range(sheet.nrows)]
    workbook.release_resources()
    return rows_to_dicts(rows)


def rows_to_dicts(rows: list[Any]) -> list[dict[str, str]]:
    header_index = None
    headers: list[str] = []
    for index, row in enumerate(rows[:30]):
        candidate = [normalize_cell(v) for v in row]
        if any("SPU" in value.upper() for value in candidate if value):
            header_index = index
            headers = candidate
            break
    if header_index is None:
        raise ValueError("在工作表前 30 行中未找到 SPU 表头。")
    unique_headers: list[str] = []
    seen: dict[str, int] = {}
    for index, header in enumerate(headers, start=1):
        base = header or f"未命名列{index}"
        seen[base] = seen.get(base, 0) + 1
        unique_headers.append(base if seen[base] == 1 else f"{base}__{seen[base]}")
    result: list[dict[str, str]] = []
    for row in rows[header_index + 1 :]:
        values = [normalize_cell(v) for v in row]
        if not any(values):
            continue
        result.append({header: (values[i] if i < len(values) else "") for i, header in enumerate(unique_headers)})
    return result


def read_spu_rows(path: Path, sheet_name: str) -> list[dict[str, str]]:
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xlsm", ".xltx", ".xltm"}:
        return _read_xlsx(path, sheet_name)
    if suffix == ".xls":
        return _read_xls(path, sheet_name)
    raise ValueError(f"不支持的 Excel 格式：{path.suffix}")


def find_spu_matches(rows: list[dict[str, str]], spu: str) -> tuple[list[dict[str, str]], list[str]]:
    if not rows:
        return [], []
    keys = list(rows[0])
    preferred = ["主SPU(amz)", "SPU(业务通用)"]
    spu_keys = [key for key in preferred if key in keys]
    spu_keys += [key for key in keys if "SPU" in key.upper() and key not in spu_keys]
    target = spu.casefold()
    matches = [row for row in rows if any(row.get(key, "").casefold() == target for key in spu_keys)]
    return matches, spu_keys


def select_reference_folder(sku_dir: Path, spu: str, external: Path | None) -> Path:
    if external is None:
        return sku_dir / "上身"
    by_sku = external / sku_dir.name
    if by_sku.is_dir():
        return by_sku
    by_spu = external / spu
    if by_spu.is_dir():
        return by_spu
    return external


def make_job_id(sku: str, base_image: Path) -> str:
    digest = hashlib.sha1(str(base_image).encode("utf-8")).hexdigest()[:8]
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", base_image.stem).strip("_") or "image"
    return f"{sku}--{stem}--{digest}"


def inventory(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    excel = Path(args.excel).resolve()
    output = Path(args.output).resolve()
    external = Path(args.reference_root).resolve() if args.reference_root else None
    if not root.is_dir():
        raise SystemExit(f"目标路径不存在：{root}")
    if not excel.is_file():
        raise SystemExit(f"Excel 不存在：{excel}")
    rows = read_spu_rows(excel, args.sheet)
    jobs: list[dict[str, Any]] = []
    sku_summaries: list[dict[str, Any]] = []
    warnings: list[str] = []
    for sku_dir in sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name.casefold()):
        if sku_dir.name in {"替换结果", "弃用", "生成记录", "runninghub_logs"}:
            continue
        spu = derive_spu(sku_dir.name)
        if not spu or "-" not in sku_dir.name:
            warnings.append(f"跳过非 SKU 文件夹：{sku_dir.name}")
            continue
        matches, searched_columns = find_spu_matches(rows, spu)
        selected = matches[0] if matches else {}
        category_data = {key: value for key, value in selected.items() if ("类目" in key or "目录" in key) and value}
        prompt_context = read_text_optional(sku_dir / "prompt.txt")
        base_images = direct_images(sku_dir)
        reference_folder = select_reference_folder(sku_dir, spu, external)
        references = direct_images(reference_folder)
        blockers: list[str] = []
        if not matches:
            blockers.append(f"SPU数据未找到 {spu}")
        elif not category_data:
            blockers.append(f"SPU数据已找到 {spu}，但类目/目录字段为空")
        if len(matches) > 1:
            warnings.append(f"{sku_dir.name}: SPU {spu} 匹配 {len(matches)} 行，清单暂取第一行，生成前需核对")
        if not base_images:
            blockers.append("SKU 根目录没有图1")
        if not references:
            blockers.append(f"参考文件夹没有图2：{reference_folder}")
        sku_summaries.append({
            "sku": sku_dir.name,
            "spu": spu,
            "sku_dir": str(sku_dir.resolve()),
            "spu_match_count": len(matches),
            "spu_columns_searched": searched_columns,
            "category_data": category_data,
            "prompt_txt": prompt_context,
            "reference_folder": str(reference_folder.resolve()),
            "base_image_count": len(base_images),
            "reference_image_count": len(references),
            "blockers": blockers,
        })
        for base_image in base_images:
            job_id = make_job_id(sku_dir.name, base_image)
            jobs.append({
                "id": job_id,
                "sku": sku_dir.name,
                "spu": spu,
                "sku_dir": str(sku_dir.resolve()),
                "base_image": str(base_image),
                "product_images": [str(p) for p in references],
                "category_data": category_data,
                "prompt_txt": prompt_context,
                "prompt": "",
                "model": "",
                "aspect_ratio": "auto",
                "resolution": "2k",
                "quality": "high",
                "background": "auto",
                "output_format": "png",
                "output_path": str((sku_dir / "替换结果" / f"{base_image.stem}__产品替换.png").resolve()),
                "status": "blocked" if blockers else "needs_prompt",
                "blocker": "; ".join(blockers),
                "task_id": "",
                "provider_status": "",
                "attempt": 0,
                "review_reason": "",
                "qc_retry_count": 0,
                "prompt_history": [],
                "review_history": [],
            })
    run_log = output.parent / "runninghub_logs" / f"{output.stem}.jsonl"
    manifest = {
        "schema_version": 1,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "root": str(root),
        "excel": str(excel),
        "sheet": args.sheet,
        "reference_root": str(external) if external else "",
        "run_log": str(run_log.resolve()),
        "supported_models": list(MODELS),
        "warnings": warnings,
        "skus": sku_summaries,
        "jobs": jobs,
    }
    atomic_write_json(output, manifest)
    print_json({
        "manifest": str(output),
        "sku_count": len(sku_summaries),
        "job_count": len(jobs),
        "blocked_jobs": sum(job["status"] == "blocked" for job in jobs),
        "warnings": warnings,
    })
    return 0


def validate_job(job: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    job_id = job.get("id", "<无ID>")
    for key in ("base_image", "sku_dir", "output_path"):
        if not job.get(key):
            errors.append(f"{job_id}: 缺少 {key}")
    base = Path(job.get("base_image", ""))
    if not base.is_file():
        errors.append(f"{job_id}: 图1不存在 {base}")
    refs = [Path(p) for p in job.get("product_images", [])]
    if not refs:
        errors.append(f"{job_id}: 没有图2")
    for ref in refs:
        if not ref.is_file():
            errors.append(f"{job_id}: 图2不存在 {ref}")
    if not job.get("category_data"):
        errors.append(f"{job_id}: 缺少 Excel 类目信息，不能判断替换产品品类")
    if not str(job.get("prompt", "")).strip():
        errors.append(f"{job_id}: prompt 为空，必须肉眼分析后手写")
    model = job.get("model", "")
    if model not in MODELS:
        errors.append(f"{job_id}: model 无效 {model!r}")
    elif 1 + len(refs) > MODELS[model]["max_images"]:
        errors.append(f"{job_id}: 图1+图2共 {1 + len(refs)} 张，超过模型上限 {MODELS[model]['max_images']}")
    if str(job.get("resolution", "2k")).lower() not in {"1k", "2k", "4k"}:
        errors.append(f"{job_id}: resolution 仅支持 1k/2k/4k")
    return errors


def validate_manifest(args: argparse.Namespace) -> int:
    path = Path(args.manifest).resolve()
    manifest = load_json(path)
    errors: list[str] = []
    ready = 0
    for job in manifest.get("jobs", []):
        if job.get("status") in TERMINAL_STATUSES or job.get("status") in {"downloaded", "needs_qc_retry"}:
            continue
        job_errors = validate_job(job)
        errors.extend(job_errors)
        if not job_errors:
            ready += 1
    print_json({"manifest": str(path), "ready_jobs": ready, "errors": errors})
    return 1 if errors else 0


def compose_prompt_command(args: argparse.Namespace) -> int:
    context = read_text_optional(Path(args.prompt_file).resolve()) if args.prompt_file else ""
    if context and not args.prompt_intent_applied:
        raise SystemExit(
            "prompt.txt 非空：必须先语义分析，再使用 --prompt-intent-applied 确认已将需求融入英文提示词。"
        )
    prompt = compose_product_prompt(
        args.product,
        args.product_reference,
        args.extra_instruction,
    )
    print_json({
        "product": str(args.product).strip().strip("{} "),
        "product_reference": str(args.product_reference or args.product).strip().strip("{} "),
        "prompt_file": str(Path(args.prompt_file).resolve()) if args.prompt_file else "",
        "prompt_txt": context,
        "prompt_txt_semantically_applied": bool(context and args.prompt_intent_applied),
        "extra_instructions": args.extra_instruction,
        "prompt": prompt,
    })
    return 0


def resolve_api_key(explicit: str | None) -> str:
    key = (explicit or os.environ.get("RUNNINGHUB_API_KEY") or "").strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    if not key:
        raise RuntimeError("未提供 RunningHub API key；请使用 RUNNINGHUB_API_KEY 或 --api-key。")
    return key


def extract_body(response: requests.Response) -> dict[str, Any]:
    try:
        body = response.json()
        return body if isinstance(body, dict) else {"data": body}
    except ValueError:
        return {"raw": response.text[:2000]}


def post_with_retries(
    session: requests.Session,
    url: str,
    headers: dict[str, str],
    *,
    json_body: dict[str, Any] | None = None,
    files: dict[str, Any] | None = None,
    timeout: int = 120,
    attempts: int = 3,
) -> requests.Response:
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            response = session.post(url, headers=headers, json=json_body, files=files, timeout=timeout)
            if response.status_code not in TRANSIENT_HTTP or attempt == attempts:
                return response
        except requests.RequestException as exc:
            last_error = exc
            if attempt == attempts:
                raise
        time.sleep(min(2 ** attempt, 8))
    raise RuntimeError(f"请求失败：{last_error}")


def upload_image(session: requests.Session, api_key: str, path: Path, logger: JsonlLogger, job_id: str) -> str:
    headers = {"Authorization": f"Bearer {api_key}"}
    with path.open("rb") as stream:
        response = post_with_retries(
            session,
            UPLOAD_URL,
            headers,
            files={"file": (path.name, stream)},
            timeout=180,
        )
    body = extract_body(response)
    logger.write("upload_response", job_id=job_id, file=path.name, http_status=response.status_code, response=body)
    if response.status_code >= 400:
        raise RuntimeError(f"上传失败 HTTP {response.status_code}: {body.get('message') or body.get('raw')}")
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    url = data.get("download_url") or data.get("downloadUrl") or data.get("url") or body.get("url")
    if not url:
        raise RuntimeError(f"上传成功响应中没有下载地址：{sanitize(body)}")
    return str(url)


def image_data_uri(path: Path) -> str:
    mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def build_payload(job: dict[str, Any], image_urls: list[str]) -> dict[str, Any]:
    model = MODELS[job["model"]]
    payload: dict[str, Any] = {
        "prompt": str(job["prompt"]).strip(),
        "imageUrls": image_urls,
        "resolution": str(job.get("resolution") or "2k").lower(),
    }
    aspect_ratio = str(job.get("aspect_ratio") or "auto").strip()
    if aspect_ratio.lower() not in {"", "auto", "empty"}:
        payload["aspectRatio"] = aspect_ratio
    if model["quality"]:
        payload["quality"] = str(job.get("quality") or "high").lower()
    if model["advanced"]:
        payload["background"] = str(job.get("background") or "auto").lower()
        payload["outputFormat"] = str(job.get("output_format") or "png").lower()
    return payload


def get_task_data(body: dict[str, Any]) -> dict[str, Any]:
    data = body.get("data")
    return data if isinstance(data, dict) else body


def find_task_id(body: dict[str, Any]) -> str:
    data = get_task_data(body)
    return str(body.get("taskId") or body.get("task_id") or data.get("taskId") or data.get("task_id") or "")


def find_result_url(data: dict[str, Any]) -> str:
    results = data.get("results") or data.get("result") or []
    if isinstance(results, dict):
        results = results.get("data") or results.get("items") or [results]
    if not isinstance(results, list):
        return ""
    for item in results:
        if isinstance(item, dict):
            value = item.get("url") or item.get("outputUrl") or item.get("downloadUrl")
            if value:
                return str(value)
        elif isinstance(item, str) and item.startswith(("http://", "https://")):
            return item
    return ""


def append_prompt_record(job: dict[str, Any], endpoint: str) -> None:
    log_dir = Path(job["sku_dir"]) / "生成记录"
    log_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "time": now_iso(),
        "job_id": job["id"],
        "sku": job["sku"],
        "spu": job["spu"],
        "base_image": job["base_image"],
        "product_images": job["product_images"],
        "category_data": job.get("category_data", {}),
        "prompt_txt": job.get("prompt_txt", ""),
        "prompt": job["prompt"],
        "model": job["model"],
        "endpoint": endpoint,
        "task_id": job.get("task_id", ""),
    }
    with (log_dir / "生成提示词.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")


class ManifestState:
    def __init__(self, path: Path, data: dict[str, Any]):
        self.path = path
        self.data = data
        self.lock = threading.Lock()

    def checkpoint(self) -> None:
        with self.lock:
            self.data["updated_at"] = now_iso()
            atomic_write_json(self.path, self.data)


def submit_job(
    job: dict[str, Any],
    state: ManifestState,
    logger: JsonlLogger,
    session: requests.Session,
    api_key: str,
) -> None:
    model = MODELS[job["model"]]
    images = [Path(job["base_image"])] + [Path(p) for p in job["product_images"]]
    input_mode = str(job.get("image_input_mode") or "upload").lower()
    if input_mode == "base64":
        logger.write("base64_input_start", job_id=job["id"], image_count=len(images), model=job["model"])
        image_urls = [image_data_uri(path) for path in images]
    else:
        logger.write("upload_start", job_id=job["id"], image_count=len(images), model=job["model"])
        image_urls = [upload_image(session, api_key, path, logger, job["id"]) for path in images]
    payload = build_payload(job, image_urls)
    endpoint = model["endpoint"]
    logger.write(
        "submit_request",
        job_id=job["id"],
        model=job["model"],
        endpoint=endpoint,
        request={
            **payload,
            "imageUrls": [Path(p).name for p in [job["base_image"], *job["product_images"]]],
            "imageInputMode": input_mode,
        },
    )
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    response = post_with_retries(session, f"{BASE_URL}/{endpoint}", headers, json_body=payload, timeout=180)
    body = extract_body(response)
    logger.write("submit_response", job_id=job["id"], http_status=response.status_code, response=body)
    if response.status_code >= 400:
        raise RuntimeError(f"提交失败 HTTP {response.status_code}: {body.get('errorMessage') or body.get('message') or body.get('raw')}")
    task_id = find_task_id(body)
    if not task_id:
        raise RuntimeError(f"提交响应没有 taskId：{sanitize(body)}")
    with state.lock:
        job["task_id"] = task_id
        job["status"] = "submitted"
        job["provider_status"] = str(get_task_data(body).get("status") or "RUNNING").upper()
        job["attempt"] = int(job.get("attempt") or 0) + 1
        job["submitted_at"] = now_iso()
        state.data["updated_at"] = now_iso()
        atomic_write_json(state.path, state.data)
        append_prompt_record(job, endpoint)
    logger.write("task_checkpointed", job_id=job["id"], task_id=task_id, status=job["provider_status"])


def poll_job(
    job: dict[str, Any],
    state: ManifestState,
    logger: JsonlLogger,
    session: requests.Session,
    api_key: str,
    max_poll_seconds: int,
) -> None:
    task_id = str(job.get("task_id") or "")
    if not task_id:
        raise RuntimeError("没有 task_id，不能轮询")
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    started = time.monotonic()
    last_status = ""
    consecutive_errors = 0
    while time.monotonic() - started < max_poll_seconds:
        try:
            response = session.post(QUERY_URL, headers=headers, json={"taskId": task_id}, timeout=60)
            body = extract_body(response)
            if response.status_code >= 400:
                raise RuntimeError(f"HTTP {response.status_code}: {body.get('message') or body.get('raw')}")
            data = get_task_data(body)
            status = str(data.get("status") or "UNKNOWN").upper()
            consecutive_errors = 0
            if status != last_status:
                logger.write("task_status", job_id=job["id"], task_id=task_id, status=status, response=body)
                last_status = status
                with state.lock:
                    job["provider_status"] = status
                    job["status"] = "running" if status not in {"SUCCESS", "FAILED"} else job["status"]
                    state.data["updated_at"] = now_iso()
                    atomic_write_json(state.path, state.data)
            if status == "SUCCESS":
                result_url = find_result_url(data)
                if not result_url:
                    raise RuntimeError(f"任务成功但没有结果 URL：{sanitize(data)}")
                output = Path(job["output_path"])
                output.parent.mkdir(parents=True, exist_ok=True)
                download = session.get(result_url, timeout=240)
                download.raise_for_status()
                output.write_bytes(download.content)
                if not output.is_file() or output.stat().st_size == 0:
                    raise RuntimeError("结果文件为空")
                with state.lock:
                    job["status"] = "downloaded"
                    job["provider_status"] = "SUCCESS"
                    job["completed_at"] = now_iso()
                    job["output_bytes"] = output.stat().st_size
                    state.data["updated_at"] = now_iso()
                    atomic_write_json(state.path, state.data)
                logger.write(
                    "download_complete",
                    job_id=job["id"],
                    task_id=task_id,
                    status="downloaded",
                    output_path=str(output),
                    output_bytes=output.stat().st_size,
                    usage=data.get("usage") or body.get("usage") or {},
                )
                return
            if status == "FAILED":
                message = data.get("errorMessage") or data.get("message") or data.get("errorCode") or "unknown"
                with state.lock:
                    job["status"] = "failed"
                    job["provider_status"] = "FAILED"
                    job["error"] = str(message)
                    state.data["updated_at"] = now_iso()
                    atomic_write_json(state.path, state.data)
                logger.write("task_failed", job_id=job["id"], task_id=task_id, status="FAILED", message=str(message))
                return
        except (requests.RequestException, RuntimeError) as exc:
            consecutive_errors += 1
            logger.write("poll_error", job_id=job["id"], task_id=task_id, message=str(exc), consecutive=consecutive_errors)
            if consecutive_errors >= 3:
                with state.lock:
                    job["status"] = "poll_error"
                    job["error"] = str(exc)
                    state.data["updated_at"] = now_iso()
                    atomic_write_json(state.path, state.data)
                return
        time.sleep(8)
    with state.lock:
        job["status"] = "poll_timeout"
        job["error"] = f"超过 {max_poll_seconds} 秒，保留 task_id 供恢复"
        state.data["updated_at"] = now_iso()
        atomic_write_json(state.path, state.data)
    logger.write("poll_timeout", job_id=job["id"], task_id=task_id, message=job["error"])


def process_job(
    job: dict[str, Any],
    state: ManifestState,
    logger: JsonlLogger,
    api_key: str,
    retry_failed: bool,
    max_poll_seconds: int,
) -> tuple[str, str]:
    try:
        status = str(job.get("status") or "")
        if status in TERMINAL_STATUSES or status in {"downloaded", "needs_qc_retry"}:
            return job["id"], status
        errors = validate_job(job)
        if errors:
            with state.lock:
                job["status"] = "blocked"
                job["blocker"] = "; ".join(errors)
                state.data["updated_at"] = now_iso()
                atomic_write_json(state.path, state.data)
            logger.write("job_blocked", job_id=job["id"], message=job["blocker"])
            return job["id"], "blocked"
        if status == "failed" and retry_failed:
            with state.lock:
                job["task_id"] = ""
                job["provider_status"] = ""
                job["status"] = "ready"
                job["error"] = ""
                state.data["updated_at"] = now_iso()
                atomic_write_json(state.path, state.data)
        elif status == "failed":
            return job["id"], status
        session = requests.Session()
        if not job.get("task_id"):
            submit_job(job, state, logger, session, api_key)
        poll_job(job, state, logger, session, api_key, max_poll_seconds)
        return job["id"], str(job.get("status") or "unknown")
    except Exception as exc:
        with state.lock:
            job["status"] = "error"
            job["error"] = str(exc)
            state.data["updated_at"] = now_iso()
            atomic_write_json(state.path, state.data)
        logger.write("job_error", job_id=job.get("id", ""), message=str(exc))
        return str(job.get("id", "")), "error"


def run_jobs(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).resolve()
    data = load_json(manifest_path)
    state = ManifestState(manifest_path, data)
    logger = JsonlLogger(Path(data.get("run_log") or manifest_path.with_suffix(".jsonl")))
    api_key = resolve_api_key(args.api_key)
    candidates = [
        job
        for job in data.get("jobs", [])
        if job.get("status") not in TERMINAL_STATUSES
        and job.get("status") not in {"downloaded", "needs_qc_retry"}
        and (job.get("status") != "failed" or args.retry_failed)
    ]
    logger.write(
        "run_start",
        manifest=str(manifest_path),
        job_count=len(candidates),
        max_workers=args.max_workers,
        max_poll_seconds=args.max_poll_seconds,
    )
    results: list[tuple[str, str]] = []
    with ThreadPoolExecutor(max_workers=args.max_workers) as pool:
        futures = [
            pool.submit(process_job, job, state, logger, api_key, args.retry_failed, args.max_poll_seconds)
            for job in candidates
        ]
        for future in as_completed(futures):
            results.append(future.result())
    summary: dict[str, int] = {}
    for _, status in results:
        summary[status] = summary.get(status, 0) + 1
    logger.write("run_end", summary=summary, manifest=str(manifest_path))
    print_json({"manifest": str(manifest_path), "run_log": str(logger.path), "summary": summary})
    return 1 if any(status in {"error", "failed", "blocked", "poll_error", "poll_timeout"} for _, status in results) else 0


def unique_destination(folder: Path, name: str) -> Path:
    target = folder / name
    if not target.exists():
        return target
    stem = Path(name).stem
    suffix = Path(name).suffix
    index = 2
    while True:
        candidate = folder / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def review_job(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).resolve()
    data = load_json(manifest_path)
    matches = [job for job in data.get("jobs", []) if job.get("id") == args.job_id]
    if len(matches) != 1:
        raise SystemExit(f"未找到唯一 job-id：{args.job_id}")
    job = matches[0]
    if job.get("status") != "downloaded":
        raise SystemExit(f"任务状态不是 downloaded，不能质检：{job.get('status')}")
    output = Path(job.get("output_path", ""))
    if not output.is_file():
        raise SystemExit(f"结果文件不存在：{output}")
    logger = JsonlLogger(Path(data.get("run_log") or manifest_path.with_suffix(".jsonl")))
    reviewed_at = now_iso()
    if args.reject:
        reject_dir = Path(job["sku_dir"]) / "弃用"
        reject_dir.mkdir(parents=True, exist_ok=True)
        destination = unique_destination(reject_dir, output.name)
        shutil.move(str(output), str(destination))
        retry_count = int(job.get("qc_retry_count") or 0)
        job["status"] = "needs_qc_retry" if retry_count < 1 else "rejected"
        job["rejected_path"] = str(destination.resolve())
        job.setdefault("rejected_paths", []).append(str(destination.resolve()))
        job["review_reason"] = args.reason or "未说明"
        review_path = str(destination)
    else:
        job["status"] = "accepted"
        job["review_reason"] = args.reason or "人工视觉质检通过"
        review_path = str(output)
    job.setdefault("review_history", []).append({
        "time": reviewed_at,
        "status": job["status"],
        "reason": job["review_reason"],
        "path": review_path,
        "attempt": int(job.get("attempt") or 0),
        "task_id": str(job.get("task_id") or ""),
    })
    job["reviewed_at"] = reviewed_at
    data["updated_at"] = now_iso()
    atomic_write_json(manifest_path, data)
    logger.write(
        "review_rejected" if args.reject else "review_accepted",
        job_id=job["id"],
        status=job["status"],
        reason=job["review_reason"],
        path=review_path,
    )
    print_json({"job_id": job["id"], "status": job["status"], "reason": job["review_reason"]})
    return 0


def prepare_qc_retry(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).resolve()
    data = load_json(manifest_path)
    matches = [job for job in data.get("jobs", []) if job.get("id") == args.job_id]
    if len(matches) != 1:
        raise SystemExit(f"未找到唯一 job-id：{args.job_id}")
    job = matches[0]
    if job.get("status") != "needs_qc_retry":
        raise SystemExit(f"任务状态不是 needs_qc_retry，不能准备质检重试：{job.get('status')}")
    if int(job.get("qc_retry_count") or 0) >= 1:
        raise SystemExit("该任务已经使用过唯一一次质检重试")
    prompt = str(args.prompt or "").strip()
    if args.prompt_file:
        prompt = read_text_optional(Path(args.prompt_file).resolve())
    if not prompt:
        raise SystemExit("重试 prompt 不能为空")
    previous_prompt = str(job.get("prompt") or "").strip()
    if prompt == previous_prompt:
        raise SystemExit("重试 prompt 必须根据质检问题作出调整，不能与首次 prompt 相同")
    rejected_path = Path(job.get("rejected_path") or "")
    if not rejected_path.is_file():
        raise SystemExit(f"首次弃用结果不存在，无法保留重试依据：{rejected_path}")
    output = Path(job.get("output_path") or "")
    if output.exists():
        raise SystemExit(f"结果路径已有文件，不能覆盖：{output}")

    prepared_at = now_iso()
    old_task_id = str(job.get("task_id") or "")
    job.setdefault("prompt_history", []).append({
        "time": prepared_at,
        "prompt": previous_prompt,
        "review_reason": str(job.get("review_reason") or ""),
        "attempt": int(job.get("attempt") or 0),
        "task_id": old_task_id,
        "rejected_path": str(rejected_path),
    })
    job["last_review_reason"] = str(job.get("review_reason") or "")
    job["prompt"] = prompt
    job["qc_retry_count"] = 1
    job["qc_retry_prepared_at"] = prepared_at
    job["retry_of_task_id"] = old_task_id
    job["task_id"] = ""
    job["provider_status"] = ""
    job["status"] = "ready"
    job["error"] = ""
    job["blocker"] = ""
    job["review_reason"] = ""
    for key in ("submitted_at", "completed_at", "output_bytes", "reviewed_at"):
        job.pop(key, None)
    data["updated_at"] = now_iso()
    atomic_write_json(manifest_path, data)
    logger = JsonlLogger(Path(data.get("run_log") or manifest_path.with_suffix(".jsonl")))
    logger.write(
        "qc_retry_prepared",
        job_id=job["id"],
        status="ready",
        retry_count=job["qc_retry_count"],
        retry_of_task_id=old_task_id,
        review_reason=job["last_review_reason"],
    )
    print_json({
        "job_id": job["id"],
        "status": job["status"],
        "qc_retry_count": job["qc_retry_count"],
        "retry_of_task_id": old_task_id,
    })
    return 0


def show_status(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).resolve()
    data = load_json(manifest_path)
    summary: dict[str, int] = {}
    unresolved: list[dict[str, str]] = []
    for job in data.get("jobs", []):
        status = str(job.get("status") or "unknown")
        summary[status] = summary.get(status, 0) + 1
        if status not in TERMINAL_STATUSES:
            unresolved.append({"id": job.get("id", ""), "status": status, "task_id": job.get("task_id", ""), "error": job.get("error") or job.get("blocker") or ""})
    print_json({"manifest": str(manifest_path), "summary": summary, "unresolved": unresolved})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="RunningHub SKU 商品替换：清点、可恢复生成与质检归档")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_inventory = subparsers.add_parser("inventory", help="读取 SKU/Excel/图片并创建待人工写提示词的任务清单")
    p_inventory.add_argument("--root", required=True)
    p_inventory.add_argument("--excel", required=True)
    p_inventory.add_argument("--sheet", default="SPU数据")
    p_inventory.add_argument("--reference-root")
    p_inventory.add_argument("--output", required=True)
    p_inventory.set_defaults(func=inventory)

    p_validate = subparsers.add_parser("validate", help="生成前验证清单、图片、提示词与模型")
    p_validate.add_argument("--manifest", required=True)
    p_validate.set_defaults(func=validate_manifest)

    p_compose = subparsers.add_parser("compose-prompt", help="预览经 prompt.txt 语义融合后的最终英文提示词")
    p_compose.add_argument("--product", required=True, help="根据表格类目确定的英文产品名称")
    p_compose.add_argument("--product-reference", help="第二句的简化产品名，用于避免重复版型形容词")
    p_compose.add_argument("--prompt-file", help="可选 SKU 根目录 prompt.txt；仅记录原始需求，绝不原样追加")
    p_compose.add_argument("--prompt-intent-applied", action="store_true", help="确认已人工分析并将 prompt.txt 语义融入参数")
    p_compose.add_argument("--extra-instruction", action="append", default=[], help="语义融合后需保留的简洁英文要求，可重复")
    p_compose.set_defaults(func=compose_prompt_command)

    p_run = subparsers.add_parser("run", help="提交或恢复 RunningHub 任务")
    p_run.add_argument("--manifest", required=True)
    p_run.add_argument("--api-key", help="优先使用 RUNNINGHUB_API_KEY，避免把 key 写入命令历史")
    p_run.add_argument("--max-workers", type=int, default=2)
    p_run.add_argument("--max-poll-seconds", type=int, default=1200)
    p_run.add_argument("--retry-failed", action="store_true", help="明确重新提交 provider FAILED 的付费任务")
    p_run.set_defaults(func=run_jobs)

    p_review = subparsers.add_parser("review", help="人工质检通过，或移动到 SKU/弃用")
    p_review.add_argument("--manifest", required=True)
    p_review.add_argument("--job-id", required=True)
    choice = p_review.add_mutually_exclusive_group(required=True)
    choice.add_argument("--accept", action="store_true")
    choice.add_argument("--reject", action="store_true")
    p_review.add_argument("--reason")
    p_review.set_defaults(func=review_job)

    p_qc_retry = subparsers.add_parser("prepare-qc-retry", help="分析首次质检问题并用调整后的提示词准备唯一一次重试")
    p_qc_retry.add_argument("--manifest", required=True)
    p_qc_retry.add_argument("--job-id", required=True)
    prompt_choice = p_qc_retry.add_mutually_exclusive_group(required=True)
    prompt_choice.add_argument("--prompt")
    prompt_choice.add_argument("--prompt-file")
    p_qc_retry.set_defaults(func=prepare_qc_retry)

    p_status = subparsers.add_parser("status", help="汇总本地清单状态和恢复句柄")
    p_status.add_argument("--manifest", required=True)
    p_status.set_defaults(func=show_status)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "max_workers", 1) < 1 or getattr(args, "max_workers", 1) > 8:
        parser.error("--max-workers 必须为 1..8")
    if getattr(args, "max_poll_seconds", 60) < 60:
        parser.error("--max-poll-seconds 至少 60")
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        safe_console_print("已中断；任务 ID 与当前状态保留在 manifest 中，可用同一 run 命令恢复。", file=sys.stderr)
        return 130
    except Exception as exc:
        safe_console_print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
