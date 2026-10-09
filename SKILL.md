---
name: runninghub-product-replacer
description: Batch-replace a specified apparel product in SKU model images with references from each SKU's 上身 folder or a user-supplied folder, using SPU data from Excel, manually authored visual prompts, RunningHub generation, resumable task logs, and visual quality review. Use for SKU-folder product replacement or controlled virtual try-on; do not use for unrelated image edits.
---

# RunningHub Product Replacer

Use this skill as an agent-led workflow. The helper script inventories files, reads Excel, composes the required product-replacement prompt, submits/polls RunningHub jobs, checkpoints task IDs, downloads results, and archives rejects. Inspect every relevant image yourself; product naming must remain grounded in the matched spreadsheet row.

## Inputs

Obtain:

- target root containing top-level SKU folders;
- the user-selected Excel workbook and its `SPU数据` sheet;
- RunningHub API key supplied in the conversation or already available as `RUNNINGHUB_API_KEY`;
- optional external product-reference folder;
- model choice from the five supported aliases in [references/runninghub-api.md](references/runninghub-api.md).

Never save or log the API key. Use `https://www.runninghub.ai` for this workflow. Do not rewrite it to `.cn`: keys can be region/host scoped, and the user has confirmed that this workflow's key belongs to the `.ai` service.

## Workflow

1. Read [references/workflow.md](references/workflow.md) before planning or generating.
2. Inventory without spending API credits:

   ```powershell
   py -3 "{baseDir}\scripts\runninghub_product_replace.py" inventory `
     --root "<目标路径>" --excel "<工作簿.xlsx>" `
     --output "<目标路径>\替换任务.json"
   ```

   Add `--reference-root "<用户指定图2文件夹>"` when applicable. The script derives SPU from the SKU folder name by taking the part before the first `-`, searches `SPU数据`, and records `一级类目-AM` / `二级类目-AM` / `三级类目-AM` plus any other requested category fields.
3. Inspect every base image and product reference visually. For every SKU, use the most specific nonblank matched spreadsheet category (`三级目录-AM` / `三级类目-AM`, then broader category fields if needed) to write a natural English product phrase. Use the detailed phrase in the first sentence and, when it includes fit or styling modifiers, a concise product noun in the second sentence:

   ```text
   Dress the model from Image 1 in the {product} shown in Image 2. Accurately replicate the fit and drape of the {product reference} as seen in Image 2, allowing the model's physique to be altered to match that look.
   ```

   Do not add a cleanliness clause or any other default suffix. If `<SKU>/prompt.txt` exists and is nonblank, treat it as instructions for revising the base prompt, not as text to append. Analyze each requirement, translate its meaning into concise natural English, and integrate it where it belongs: absorb product/fit attributes into `{product}` or the existing fit clause; add only genuinely separate quality or preservation constraints as short English sentences; remove duplicate meaning. Never paste the Chinese source text into the final prompt. An explicit current user instruction still has priority.

   Example: for product `sweater` and `prompt.txt` content `毛衣为宽松版型，避免画面噪点。`, use:

   ```text
   Dress the model from Image 1 in the loose-fitting sweater shown in Image 2. Accurately replicate the fit and drape of the sweater as seen in Image 2, allowing the model's physique to be altered to match that look. Avoid image noise.
   ```

   Use `compose-prompt` to preview the exact final string. When a nonblank prompt file is supplied, `--prompt-intent-applied` is mandatory; pass a simplified second product reference when needed and each separate normalized English constraint through `--extra-instruction`. Preserve the original file text in each job's `prompt_txt`, put only the integrated English result in `prompt`, set `model`, and leave `status` as `ready`.

   ```powershell
   py -3 "{baseDir}\scripts\runninghub_product_replace.py" compose-prompt `
     --product "loose-fitting sweater" `
     --product-reference "sweater" `
     --prompt-file "<SKU>\prompt.txt" `
     --prompt-intent-applied `
     --extra-instruction "Avoid image noise."
   ```

   Omit the prompt-file options when the file does not exist. Do not infer product identity from filenames, translate `prompt.txt` mechanically without understanding it, or replace spreadsheet evidence with an automated guess.
4. Validate the edited manifest:

   ```powershell
   py -3 "{baseDir}\scripts\runninghub_product_replace.py" validate --manifest "<替换任务.json>"
   ```

5. Before the paid/asynchronous stage, report the manifest path, output directory, log path, expected artifact count, selected model(s), and concurrency. Run in a resumable terminal/session and surface confirmed progress at least once per 60 seconds:

   ```powershell
   py -3 "{baseDir}\scripts\runninghub_product_replace.py" run `
     --manifest "<替换任务.json>" --max-workers 2
   ```

   The script checkpoints each `task_id` immediately. On reconnect, run the same command; it polls saved task IDs and does not blindly resubmit them. Use `--retry-failed` only after examining the failure and deciding that another paid submission is warranted.
   When the v2 binary upload endpoint is unavailable but the model API is healthy, a job may explicitly set `"image_input_mode": "base64"`; the helper then sends local references as Base64 data URIs supported by the model API. Use this only as a diagnosed fallback. The logger omits all Base64 content.
6. Inspect each downloaded result at original detail. Judge product identity, exact silhouette/proportions, edit scope, preserved person/pose/background, anatomy/occlusion, and surface cleanliness. Do not accept an image merely because the provider reports success.
7. Mark the result:

   ```powershell
   py -3 "{baseDir}\scripts\runninghub_product_replace.py" review `
     --manifest "<替换任务.json>" --job-id "<id>" --accept

   py -3 "{baseDir}\scripts\runninghub_product_replace.py" review `
     --manifest "<替换任务.json>" --job-id "<id>" --reject `
     --reason "版型或画面质量问题"
   ```

   Rejection moves the generated file into the SKU's `弃用` folder. A first quality rejection becomes `needs_qc_retry`, not a terminal result. Inspect the rejected image at original detail, identify the concrete failure, and rewrite the prompt to address that failure while preserving the user's explicit prompt requirements. Do not merely append generic quality words or resubmit the same prompt.
8. Prepare exactly one quality retry with the revised prompt, then run the manifest normally:

   ```powershell
   py -3 "{baseDir}\scripts\runninghub_product_replace.py" prepare-qc-retry `
     --manifest "<替换任务.json>" --job-id "<id>" `
     --prompt-file "<调整后的提示词.txt>"

   py -3 "{baseDir}\scripts\runninghub_product_replace.py" run `
     --manifest "<替换任务.json>" --max-workers 2
   ```

   The command preserves the first rejected image and its reason, clears the old provider task ID, and checkpoints the revised prompt as the job's only quality retry. Inspect the retry result again. Accept it when qualified; if it still fails, reject it as final. Never perform a second quality retry unless the user explicitly changes this limit.

## Completion

Finish only when all requested base images have an accepted output, a final rejection after the one allowed quality retry, or an explicitly reported blocker. A `needs_qc_retry` job is unfinished. Report first-pass rejects, quality retries, accepted/final-rejected/failed counts, output and `弃用` locations, manifest path, prompt-log path, RunningHub JSONL log path, task IDs for unresolved jobs, and any endpoint/auth/polling failure layer.
