from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "runninghub_product_replace.py"


def run_cli(*args: str, expect_success: bool = True) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    if expect_success and result.returncode != 0:
        raise AssertionError(f"command failed: {result.stderr}\n{result.stdout}")
    return result


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="runninghub-qc-retry-") as temp:
        root = Path(temp)
        sku_dir = root / "测试SKU副本"
        result_dir = sku_dir / "替换结果"
        result_dir.mkdir(parents=True)
        output = result_dir / "结果.png"
        output.write_bytes(b"first-result")
        manifest = root / "manifest.json"
        data = {
            "updated_at": "",
            "run_log": str(root / "run.jsonl"),
            "jobs": [{
                "id": "测试SKU副本--图1--12345678",
                "sku": "测试SKU副本",
                "spu": "测试SKU",
                "sku_dir": str(sku_dir),
                "base_image": str(sku_dir / "图1.png"),
                "product_images": [str(sku_dir / "上身" / "图2.png")],
                "category_data": {"三级目录-AM": "长裤"},
                "prompt": "首次提示词",
                "model": "gpt-image-2.5/sunburst/image-to-image/stable-token",
                "output_path": str(output),
                "status": "downloaded",
                "task_id": "task-first",
                "provider_status": "SUCCESS",
                "attempt": 1,
                "review_reason": "",
                "qc_retry_count": 0,
            }],
        }
        save(manifest, data)
        job_id = data["jobs"][0]["id"]

        run_cli("review", "--manifest", str(manifest), "--job-id", job_id, "--reject", "--reason", "图2上衣被错误带入")
        first = load(manifest)["jobs"][0]
        assert first["status"] == "needs_qc_retry"
        assert first["qc_retry_count"] == 0
        assert not output.exists()
        assert Path(first["rejected_path"]).is_file()

        run_cli(
            "prepare-qc-retry",
            "--manifest", str(manifest),
            "--job-id", job_id,
            "--prompt", "仅替换下装，完整保留图1原上衣。",
        )
        prepared_data = load(manifest)
        prepared = prepared_data["jobs"][0]
        assert prepared["status"] == "ready"
        assert prepared["qc_retry_count"] == 1
        assert prepared["task_id"] == ""
        assert prepared["retry_of_task_id"] == "task-first"
        assert prepared["prompt_history"][0]["prompt"] == "首次提示词"

        output.write_bytes(b"second-result")
        prepared["status"] = "downloaded"
        prepared["task_id"] = "task-second"
        prepared["provider_status"] = "SUCCESS"
        prepared["attempt"] = 2
        save(manifest, prepared_data)
        run_cli("review", "--manifest", str(manifest), "--job-id", job_id, "--reject", "--reason", "重试后仍不合格")
        final = load(manifest)["jobs"][0]
        assert final["status"] == "rejected"
        assert final["qc_retry_count"] == 1
        assert len(final["rejected_paths"]) == 2
        assert all(Path(path).is_file() for path in final["rejected_paths"])

        blocked = run_cli(
            "prepare-qc-retry",
            "--manifest", str(manifest),
            "--job-id", job_id,
            "--prompt", "第三次提示词",
            expect_success=False,
        )
        assert blocked.returncode != 0
        assert "不能准备质检重试" in blocked.stderr
    print("qc retry flow: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
