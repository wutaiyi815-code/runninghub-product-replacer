from __future__ import annotations

import importlib.util
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "runninghub_product_replace.py"
SPEC = importlib.util.spec_from_file_location("runninghub_product_replace", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def main() -> int:
    product = "loose-fitting sweater"
    expected = (
        "Dress the model from Image 1 in the loose-fitting sweater shown in Image 2. "
        "Accurately replicate the fit and drape of the loose-fitting sweater as seen in Image 2, "
        "allowing the model's physique to be altered to match that look."
    )
    without_context = MODULE.compose_product_prompt(product)
    assert without_context == expected
    assert "clean" not in without_context.lower()

    instruction = "Avoid image noise."
    with_instruction = MODULE.compose_product_prompt(
        product,
        "sweater",
        [instruction],
    )
    expected_with_instruction = (
        "Dress the model from Image 1 in the loose-fitting sweater shown in Image 2. "
        "Accurately replicate the fit and drape of the sweater as seen in Image 2, "
        "allowing the model's physique to be altered to match that look. "
        "Avoid image noise."
    )
    assert with_instruction == expected_with_instruction
    assert with_instruction.count(product) == 1

    braced = MODULE.compose_product_prompt("{loose-fitting sweater}")
    assert braced == expected
    print("prompt template: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
