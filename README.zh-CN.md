# Zotero Vectorize

[![Zotero Plugins grade](https://zoteroplugins.org/badge/zotero-vectorize.svg)](https://zoteroplugins.org/p/zotero-vectorize)
[![Release](https://img.shields.io/github/v/release/yckbz/zotero-vectorize)](https://github.com/yckbz/zotero-vectorize/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/yckbz/zotero-vectorize/total)](https://github.com/yckbz/zotero-vectorize/releases)
![Zotero 7+](https://img.shields.io/badge/Zotero-7%2B-CC2936)

[English](README.md)

在 Zotero 中按语义搜索文献，找到 PDF 中的相关段落，再直接打开对应页面。Zotero Vectorize 是一款以本地运行为主的桌面插件，支持中文查英文文献、英文查中文文献。

<p align="center">
  <img src="docs/images/command-palette-cross-lingual.png" width="760" alt="命令面板：中文查询召回英文论文，并列出命中的 PDF 段落和页码">
  <br>
  <sub>中文查询召回英文论文，并列出命中段落及其 PDF 页码。</sub>
</p>

## 安装与第一次搜索

1. 从 [GitHub Releases](https://github.com/yckbz/zotero-vectorize/releases) 下载 `zotero-vectorize.xpi`，也可以[从源码构建](#从源码构建)。
2. 在 Zotero 打开**工具 → 插件**，点齿轮图标，选择**从文件安装插件…**，选中下载的 XPI。
3. 打开 **Zotero 设置 → Zotero Vectorize**，点击**下载 / 校验本地模型**，安装默认的多语言 MiniLM 模型。首次下载需要联网，文件准备好后推理在本机运行。
4. 在 Zotero 顶部搜索框输入查询，或用 macOS 的 **⌘K**、Windows 或 Linux 的 **Ctrl+K** 打开命令面板。可选择**混合**、**元数据**或**全文段落**，并在全部文献和当前分类之间切换。选择结果中的段落即可打开对应的 PDF 页面。

<p align="center">
  <img src="docs/images/toolbar-search-popover.png" width="600" alt="Zotero 顶部搜索框下方显示的语义搜索结果">
</p>

在文献详情面板打开**语义相似文献**，可以查看库中与当前条目相关的文献。

跨语言语义检索使用所选的嵌入模型。在插件搜索设置中可开启**允许普通数字匹配上下标数字**，例如用 `x2` 查找 `x₂` 或 `x²`。

开启**全文检索时跳过参考文献列表**后，搜索某篇文献的题目不会再命中引用它的文献的参考文献页。该选项只影响检索，不改动索引，可随时开关；目前只识别西文格式的参考文献，中文（GB/T 7714）条目仍会被检索。

插件声明的最低版本为 Zotero 7.0。

## 索引

- 插件默认在后台建立索引。全库扫描优先索引题录，同时准备 PDF 切片。题录阶段结束后再生成全文向量，各阶段的结果会陆续可搜。
- 设置页按**已向量化 / 已索引**显示文献和分块数量。例如，分块显示 `0 / 100` 表示 100 个分块已可用文本检索，向量数为 0。可点**立即增量索引**主动检查变更。
- PDF 默认**切片长度 1024 字符、重叠 128 字符、每份附件最多 64 页**。页数设为 **0** 可索引全部页面。调整切片或页数上限后，使用**全量重建索引**将新设置应用到已索引的 PDF。
- 大文献库首次建立向量索引需要时间。后续增量扫描会复用未变化的记录。

<p align="center">
  <img src="docs/images/index-status.png" width="560" alt="插件设置中的索引状态">
</p>

## 向量化引擎

| 引擎 | 设置方法 |
| --- | --- |
| **本地 ONNX / WASM**（默认） | 在插件设置中下载模型。默认使用多语言 MiniLM L12，推理在本机的 CPU Worker 中运行。 |
| **Ollama** | 启动 Ollama，选择服务端已安装的嵌入模型，并在插件设置中测试连接。默认服务地址为 `http://localhost:11434`。 |
| **OpenAI 兼容 API** | 填写 API 地址、密钥和嵌入模型。插件会将待向量化的文本发到所配置的服务。 |

点击**应用模型设置**切换模型，并选择是否保留旧向量。切回已保留的模型时，插件会加载已有索引并检查文献变更。**向量索引管理**可查看各模型的题录和全文覆盖情况，也可删除指定模型的向量。

## 通过 Zotero 同步向量索引

在使用同一 Zotero 账号的桌面设备上，先完成「我的文库」的 WebDAV 附件同步设置。在 **Zotero 设置 → Zotero Vectorize → 通过 Zotero 同步向量索引** 中，将一台设备设为**发布本机索引**，其余设备设为**接收共享索引**。插件默认关闭此功能，可以点**立即检查同步**查看状态。

发布端通过 Zotero 上传有变动的分片，再更新清单附件。接收端可跨代复用已校验的分片。初次同步会传输当前模型的完整共享索引，整代上限为 1 GiB（WebDAV 压缩前）。分片大小默认上限为 32 MiB，可在「高级设置」中选择 8、16、32、64、128 或 256 MiB。分片越小，每次需要重传的单个文件越小，附件数量和 WebDAV 检查次数也会增加。

请一起升级参与同步的设备。新版协议首次发布会完整上传一代索引。发布端会先处理旧版未完成的发布，接收端在等待发布端升级时仍可搜索最近一份已校验的共享索引。

本地 ONNX 与 Ollama 模型需要匹配版本。使用 OpenAI 兼容模型时，在各台设备上填写相同的 Base URL 和模型名，选择相同的输出维度，并各自填写 API Key。维度设为 `0` 时，插件会验证服务实际返回的维度。索引包通过地址指纹匹配 API 服务，API Key、本机路径和连接配置保留在设备上。

接收端在整代分片到齐并校验通过后切换索引。同步中断时仍可搜索最近一份已校验的共享索引和本地索引，也可以手动索引本机文献。共享索引有效期间，接收端会暂停个人库的自动向量化，群组库继续使用本地索引。点击共享段落时，插件会核对 PDF 版本，再打开对应页。

## 在 Agent 中使用 Zotero Vectorize

在 **Zotero 设置 → Zotero Vectorize → Agent 接入（MCP）** 中启用本机 MCP。选择所用的 Agent 客户端（Codex、Claude Code、Claude Desktop 或 DeepSeek Harness），点击**复制配置**，状态栏会提示配置该放在哪里。Claude Desktop 通过 `mcp-remote` 连接，需要已安装 Node.js。复制的配置包含访问令牌。使用期间请保持 Zotero 运行。

`http://127.0.0.1:23124/mcp` 接收本机只读请求，并通过服务说明提示 Agent：你问到研究问题时先检索你的文库，讲解某篇文献前先读全文。它提供三个工具：

- `search_papers` 使用「我的文库」已有索引，返回最匹配的文献及其题录、摘要和最多两段相关原文（带 PDF 页链接）。没有 PDF 的条目也会返回。`matched_in` 列出包含至少一半查询词的字段（标题、作者、摘要、全文片段），可以把按标题找到的文献本身，和只是引用了它的文献区分开。`author`、`year_from`、`year_to` 可以按作者和年份缩小范围。`match: "keyword"` 只按查询词排序，适合查找确切的术语、化学式、人名或编号。
- `get_fulltext` 按页返回文献 PDF 的正文，每次最多 64 页，可以读取超出搜索索引页数上限的页面；较长的文档用 `start_page` 接着读。也可以只返回本地 PDF 路径。
- `find_related_papers` 返回「我的文库」中与指定文献相似的文献。

Agent 会收到工具返回的题录和正文。搜索查询使用插件当前配置的嵌入服务。

## 索引导出与恢复

插件索引保存在 `<Zotero 数据目录>/zotero-vectorize/vectorize.sqlite`。插件读取 Zotero 题录和 PDF 正文，将自己的索引与 Zotero 文献库数据库和附件分开存储。

在**向量索引管理**中，选择**原生 SQLite 向量库**可为同一 Zotero 文献库导出或恢复完整快照，包含所有保留模型的向量、正文切片和索引进度。**三文件向量 JSON** 每次交换一个模型索引，可供 skill 使用。请将下列三个文件放在同一目录。

- `metadata_vectors.json`
- `fulltext_vectors.json`
- `vector_store_metadata.json`

如果旧版索引仍在同一 Zotero 数据目录，新版启动时会自动迁移。也可在关闭旧 Zotero 后，复制旧 SQLite 文件，通过**导入索引 → 原生 SQLite 向量库**导入。迁移后的旧向量按记录中的模型保存。确认原先使用了相同的本地模型文件和推理设置，或相同的 API 端点和模型版本后，可以在旧索引所在行点击**用作当前模型索引**，随后由插件检查变更。

## 从源码构建

安装 Node.js 22 或更新版本及 Python 3。Windows 使用 `python`，macOS 和 Linux 使用 `python3`。在仓库根目录执行：

```sh
npm ci
npm run verify
```

此命令会检查 TypeScript、构建并校验 XPI、运行测试。安装包位于 `dist/zotero-vectorize.xpi`。只构建安装包时，运行 `npm run package`。

用小文库做双端分片测试时，运行 `npm run package -- --sync-test-small-parts` 构建 `dist/zotero-vectorize-sync-test.xpi`。该测试构建使用 1 MiB 分片。

[MIT 许可证](LICENSE)
