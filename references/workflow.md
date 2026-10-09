# Visual planning and quality workflow

## Folder and workbook contract

- A target root contains top-level SKU folders. Example: `AE26CPQ31108-01TBLK-S`.
- Derive SPU by removing everything from the first `-` onward: `AE26CPQ31108`.
- Look up that SPU in the workbook sheet `SPU数据`. Prefer exact matches in `主SPU(amz)` and `SPU(业务通用)`; other SPU-named columns are fallback candidates.
- Read at least `一级类目-AM`, `二级类目-AM`, and `三级目录-AM` or `三级类目-AM`. Preserve all matched row values in the task manifest; never guess a missing row.
- Figure 1 candidates are image files directly in the SKU root. Do not treat files inside `上身`, `替换结果`, `弃用`, or `生成记录` as Figure 1.
- Figure 2 references come from the SKU's `上身` folder unless the user supplies a reference root. For an external root, prefer its `<SKU>` child, then `<SPU>` child, otherwise use images directly in the external root.
- If the SKU root has `prompt.txt`, read it as UTF-8/UTF-8-SIG and treat it as instructions for semantically revising the final English prompt. It does not override visible product facts or an explicit current user instruction.

## Manual image analysis

Inspect Figure 1 and each potential Figure 2. Decide explicitly:

- which visible garments/accessories in Figure 1 are replaced;
- what the workbook category says the target product is;
- whether Figure 2 contains the target product alone or alongside styling pieces;
- target silhouette: ease, shoulder line, body length, sleeve length, rise, leg shape, hem behavior, layering, color, print, trims, and special construction;
- what must remain untouched in Figure 1;
- whether multiple Figure 2 images are complementary views of the same product or conflicting alternatives.

Use only references that help the current job. Keep Figure 1 first in `imageUrls`, followed by the selected product references. Do not create a blind Cartesian product when several product photos show alternate angles of one item.

## Prompt writing

Use this base structure:

> Dress the model from Image 1 in the {product} shown in Image 2. Accurately replicate the fit and drape of the {product reference} as seen in Image 2, allowing the model's physique to be altered to match that look.

Resolve the product from the matched spreadsheet row, preferring the most specific nonblank product category. Translate that category into concise, natural English. The first sentence may include an important fit/style modifier such as `loose-fitting sweater`; the second should normally use the concise noun `sweater` when repeating the modifier would be redundant.

Do not add cleanliness, preservation, realism, negative-prompt, or other boilerplate by default. If the SKU root contains a nonblank `prompt.txt`, analyze its meaning before writing the prompt:

- absorb product type, silhouette, and fit requirements into the product phrase or the existing fit/drape sentence;
- express independent quality, preservation, or exclusion requirements as concise natural English sentences;
- omit wording whose meaning is already fully represented, and do not duplicate modifiers;
- never append the original Chinese text or perform a literal sentence-by-sentence translation.

For `毛衣为宽松版型，避免画面噪点。`, the integrated result is:

> Dress the model from Image 1 in the loose-fitting sweater shown in Image 2. Accurately replicate the fit and drape of the sweater as seen in Image 2, allowing the model's physique to be altered to match that look. Avoid image noise.

Record the source file content separately in `prompt_txt` for audit, and record only the integrated English prompt in `prompt`. The `compose-prompt` helper intentionally refuses a nonblank prompt file unless the caller passes `--prompt-intent-applied`; the agent must supply the analyzed product wording and any separate English instructions.

The fixed base template governs the first attempt. After a quality rejection, the one allowed retry may add a narrowly targeted correction based on the observed failure, as described below.

## Quality gate

Reject if any of these are materially wrong:

- wrong product category, color, print, logo, trim, construction, or layering;
- inaccurate ease, dropped shoulder, length, sleeve, waist, rise, leg/hem shape, or other fit proportions;
- unintended changes to face, hair, skin, identity, pose, hands, body proportions, unchanged garments, footwear, accessories, background, crop, perspective, or composition;
- garment-body intersections, broken anatomy, malformed hands, duplicated details, floating edges, or implausible folds/light;
- fine speckle noise, high-frequency texture, rough grain, moire, crunchy sharpening, or cluttered micro-detail.

Move rejected outputs through the script's `review --reject` command so the manifest and `弃用` folder stay synchronized. Record a concrete reason that can guide the next prompt/reference/model choice.

## One quality-retry loop

The first manual quality rejection is not terminal. The review command moves that output to `弃用` and sets the job to `needs_qc_retry`. Before spending again:

1. Inspect the rejected result, Figure 1, and all selected Figure 2 references at original detail.
2. State the exact failure: product identity/fit, edit-boundary leakage, preserved-content change, anatomy/occlusion, or surface quality.
3. Revise the prompt specifically for that failure. Preserve the user's explicit wording and constraints; add only the corrective instruction needed. Never resubmit an unchanged prompt.
4. Run `prepare-qc-retry` with the revised prompt. This preserves the prior rejected artifact and task ID in history, clears the active task ID, increments `qc_retry_count` to one, and returns the job to `ready`.
5. Submit normally and inspect the new result. Accept it if qualified. If it fails, reject it as final; no additional quality retry is allowed unless the user explicitly changes the limit.

Provider/network retries remain separate: `--retry-failed` handles diagnosed provider `FAILED` jobs and does not replace the quality-retry analysis above.
