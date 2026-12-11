# 自托管字体与多语言导出

全平台主字体统一采用甲方提供的**思源黑体字体包（Source Han Sans）**，仅使用开源许可字体（Apache-2.0 与 SIL OFL-1.1），不依赖外部字体 CDN，不分发闭源商业系统字体。

## 一、甲方提供的思源黑体主字库

未修改原件保存在 `backend/app/analysis/fonts/sourcehansans/`，启动导出前通过 `open-fonts-manifest.json` 校验 SHA-256：

| 文件 | 字族与字重 | 字节数 | 许可证 | SHA-256 |
|---|---|---:|---|---|
| `sourcehansans/SourceHanSansSC-Normal.otf` | Source Han Sans SC Normal (350) | 17,862,884 | Apache-2.0 | `36eb5329cfd4850ee95f441f5785df39e8ff0bb0cf676ff958e390b17f676632` |
| `sourcehansans/SourceHanSansCN-Medium.ttf` | Source Han Sans CN Medium (500) | 8,137,048 | Apache-2.0 | `04d8680bd5c0f0b17bd7135771b50a7c707200c597056fd90264c979a1e30594` |
| `sourcehansans/SourceHanSansCN-Bold.otf` | Source Han Sans CN Bold (700) | 9,036,076 | OFL-1.1 | `0972537ef0238ccf3f30060571981e0620525993b6f811373282e39a83aa94f6` |

## 二、前端浏览器自托管字体

用户端与管理端统一引入 `packages/shared/src/ui/fonts/source-han-sans.css`，将上述三套思源黑体按 `unicode-range` 切分为自托管 WOFF2 分片（遵守 SIL OFL-1.1 保留字名条款，分片 Web 字体族名为 `CyshuheSiYuan`，`font-weight: 400` 对应 Normal、`500` 对应 Medium、`600 700` 对应 Bold），配合 `font-display: swap` 按字符范围按需加载。阿拉伯语右起排版额外保留 `@fontsource/noto-naskh-arabic`（OFL-1.1）作小语种脚本回退。

## 三、后端文档与多语种 PDF 导出

1. **Word / Excel 导出**：全平台生成的 Word（`.docx`）与 Excel（`.xlsx`）统一声明 `Source Han Sans SC` 字族；25 套官方申报原表模板原件字节与 SHA-256 指纹保持原样不破坏，官方 PDF 原表填报写入器（`backend/app/forms/pdf_fill.py`）默认使用甲方提供的 TrueType 字体 `sourcehansans/SourceHanSansCN-Medium.ttf`。
2. **Linux 容器 LibreOffice 转换**：镜像构建阶段将三套未修改思源黑体原件直接复制至 `/usr/local/share/fonts/cyshuhe`，并经 `backend/app/analysis/fonts/fontconfig.xml` 将全部中文/拉丁办公字族（含 `Source Han Sans SC/CN`、`Microsoft YaHei`、`Calibri`、`Arial`、`仿宋`、`宋体`、`黑体` 等）按字重分别映射至 `Normal` / `Medium` / `Bold`。
3. **WeasyPrint 内置引擎与小语种脚本回退**：`pdf_renderer.py` 默认加载甲方思源黑体 Normal（常规）与 Bold（粗体），同时保留 `Noto Naskh Arabic`、`Noto Sans KR`、`Noto Sans Thai`、`Noto Sans Bengali`、`Noto Sans Hebrew`（OFL-1.1）以及 `DejaVu Sans`（覆盖 `☑`/`☐`/`✓`/`•` 符号）按文字脚本按需回退，确保 17 种官方语言零缺字。
