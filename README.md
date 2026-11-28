# runninghub-product-replacer

版本 **2026.11.28** · 发布日期 2026-11-28 · 入口 [SKILL.md](SKILL.md)

## 用途

把指定服装换到 SKU 模特图上。可接在 Eagle 场景图搬运后，也可用其他来源准备好的模特图与商品图。

## 在 Codex 中调用

将仓库中的 Skill 文件夹放入 Codex 的 skills 目录，确认入口为 `SKILL.md`。在新对话中复制下面的指令并替换占位内容。

```text
使用 $runninghub-product-replacer。处理「SKU 根目录」，产品资料用「含 SPU数据 的 Excel」。以 SKU 根图作图 1、`上身` 平铺图作图 2，用「RunningHub 模型」。
```

## 输入与交付

目标根目录须有以完整 SKU 命名的直接子目录。图 1 来自 SKU 根目录，图 2 来自 `上身` 或显式参考目录；Excel `SPU数据` 须匹配 SPU 和产品类目。SKU 根目录可放 `prompt.txt` 补充要求。

Python、openpyxl、Pillow、requests；通过 `RUNNINGHUB_API_KEY` 提供凭据。保存结果、逐图英文提示词、任务记录和质检结果。

## 详细说明

按 SKU 批量把模特图中的服装替换为产品参考图，并以 Excel 中的 SPU 类目为产品身份依据。流程包含任务盘点、提示词人工审核、RunningHub 异步生成、任务 ID 断点恢复、成图质检及一次定向质量重试。

## 基础信息

| 项目 | 内容 |
| --- | --- |
| 名称 | `runninghub-product-replacer` |
| 类型 | Codex Skill / Python 批处理工作流 |
| 源目录创建时间 | 2026-09-16 |
| 公开版本 | `2026.10.09` |
| 发布日期 | `2026.11.28` |
| 当前状态 | 可用；付费生成前要求人工确认清单和提示词 |

入口文件是 `SKILL.md`；命令行辅助程序是 `scripts/runninghub_product_replace.py`。

## 解决的问题与适用范围

适用于按 SKU 文件夹组织的服装换装、产品替换和受控虚拟试穿。它以原模特图作为 Figure 1，以选定产品图作为 Figure 2 及后续参考图，要求保留人物、姿势、背景和未指定内容。

不适用于无 SKU 文件夹结构、没有可靠产品参考、与服装无关的通用修图，或需要把多件互相冲突的产品盲目组合的任务。

## 严格输入要求

### 目录结构

目标根目录的直接子目录必须是 SKU；SKU 的 SPU 取第一个半角连字符 `-` 之前的完整文本。

```text
<目标根目录>/
  <SKU，例如 AE26CPQ31108-01TBLK-S>/
    <模特图，必须直接放在 SKU 根目录>
    上身/
      <产品参考图>
    prompt.txt              # 可选，UTF-8 或 UTF-8-SIG
```

- Figure 1 候选只读取 SKU 根目录中的图片。
- 默认从 `<SKU>/上身` 读取产品参考图。
- 若使用 `--reference-root`，按 `<外部目录>/<SKU>`、`<外部目录>/<SPU>`、外部目录根部图片的顺序选择来源。
- `替换结果`、`弃用`、`生成记录`、`runninghub_logs` 不参与输入发现。
- 支持图片：`.jpg`、`.jpeg`、`.png`、`.webp`、`.bmp`、`.tif`、`.tiff`。

### Excel

- 必须存在名为 `SPU数据` 的工作表，可用 `--sheet` 显式改名。
- SPU 必须能在 `主SPU(amz)`、`SPU(业务通用)` 或其他明确的 SPU 字段中精确匹配。
- 建议提供 `一级类目-AM`、`二级类目-AM`、`三级目录-AM` 或 `三级类目-AM`；工作流用最具体的非空类目编写英文产品名称。
- 支持 `.xlsx`、`.xlsm`、`.xltx`、`.xltm`；旧 `.xls` 需要 `xlrd`。

### 参考图顺序和数量

每个任务固定为 Figure 1 = 模特图，Figure 2 起 = 当前任务选中的产品图。多个角度属于同一产品时只选有帮助的视图，不建立无意义的笛卡尔积。总图数上限随模型而异：10、14 或 16 张，超过上限时校验会失败。

### 可选 prompt.txt

`prompt.txt` 只提供语义修改要求。必须先理解并转换为简洁英文，再融入基础提示词；禁止把中文原文机械追加到最终提示词。调用 `compose-prompt` 时，非空文件要求同时传入 `--prompt-intent-applied`。

## 环境与依赖

- Python 3.10+。
- `requests`、`openpyxl`；读取旧 `.xls` 时还需 `xlrd`。
- RunningHub API 密钥通过环境变量 `RUNNINGHUB_API_KEY` 或运行时参数提供，禁止写入仓库、清单或日志。
- 工作流使用 `https://www.runninghub.ai`，密钥可能与服务区域绑定。

安装依赖：

```powershell
python -m pip install -r requirements.txt
```

## 使用流程

先生成不收费的任务清单：

```powershell
python scripts/runninghub_product_replace.py inventory `
  --root "<目标根目录>" `
  --excel "<工作簿.xlsx>" `
  --output "<目标根目录>\替换任务.json"
```

人工检查图片、类目与提示词后，在清单的每个任务中填写支持的 `model`。默认 `aspect_ratio` 为 `auto`、`resolution` 为 `2k`，分辨率仅允许 `1k`、`2k`、`4k`。支持的模型别名以脚本中的 `MODELS` 为准。

```powershell
python scripts/runninghub_product_replace.py validate --manifest "<替换任务.json>"
python scripts/runninghub_product_replace.py run --manifest "<替换任务.json>" --max-workers 2
```

随后用 `review --accept` 或 `review --reject --reason "<原因>"` 质检。第一次质量拒绝后可用 `prepare-qc-retry` 准备一次针对失败原因的重试。远程任务 ID 会及时写入清单；中断后重新运行同一命令即可恢复轮询。

## 交付物

- 每个任务的下载结果与验收状态。
- `替换任务.json`：输入、Figure 顺序、提示词、任务 ID 和状态。
- 运行日志、提示词记录、拒绝原因及 `弃用` 文件。

完整操作规则见 `SKILL.md`、`references/workflow.md` 和 `references/runninghub-api.md`。
