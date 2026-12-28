import hashlib
import os
import re
import traceback
from pathlib import Path
from PIL import Image
from PIL import UnidentifiedImageError
from collections import Counter
from utils.logger import logger
from rich import print
import builtins

log = logger.log
not_ocrable = "该图包含技术相关内容。"


class ImageOCREnhancer:
    IMAGE_RE = re.compile(r"!\[(.*?)\]\((.*?)\)")
    OCR_START_LINE_RE = re.compile(r"^\*\[Image OCR\]\*\s*$")
    OCR_END_LINE_RE = re.compile(r"^\*\[End OCR\]\*\s*$")
    OCR_ID_RE = re.compile(r"^id:\s*(.+?)\s*$")
    PROMPT = """
请为企业知识库生成图片摘要。

## 要求：

### 结构图，层次图，模块图
- 仅提取关键模块、层次、组件、连接关系
- 可举例描述1到2个层次的具体关系，1到2个组件或模块的连接情况。
- 忽略装饰图标、颜色、按钮样式
- 不做解释和推理
- 不逐字OCR

### 界面截图
- 仅提取关键模块、层次、组件、连接关系
- 概括列表项目内容。
- 不做解释和推理
- 不逐字OCR

### 日志截图，配置截图
- 概括日志或配置的时间，顺序，内容等有效信息。
- 忽略备注等非关键信息。
- 不做解释和推理
- 不逐字OCR

### 装饰性图片或插图
- 仅输出"装饰图"

### 其它图片
- 简单描述图片内容。
- 不做解释和推理
- 不逐字OCR

## 输出：
- 一句摘要。
- 使用简体中文
- 适合RAG语义检索
- 120字以内
""".strip()

    def __init__(
        self,
        vision_client,
        vision_model: str,
        debug: bool = False,
    ):
        self.vision_client = vision_client
        self.vision_model = vision_model
        self.debug = debug
        self.stats = Counter(
            {
                "md_files": 0,
                "images_total": 0,
                "images_meaningful": 0,
                "ocr_generated_success": 0,
                "ocr_generated_failed": 0,
                "cache_hit": 0,
                "skip_small": 0,
                "skip_existing": 0,
                "missing_image": 0,
                "invalid_path": 0,
            }
        )
        # runtime memory cache
        self.caption_cache = {}
        self.root_dir = None

    def _resolve_image_path(
        self,
        md_path: Path,
        image_rel_path: str,
        root_dir=None,
    ):
        """Resolve an image reference and ensure it stays inside the allowed root."""
        raw = (image_rel_path or "").strip()
        if raw.startswith("<") and raw.endswith(">"):
            raw = raw[1:-1].strip()
        if not raw or raw.startswith("//"):
            return None
        # Reject external URLs (but keep Windows drive paths for containment check).
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", raw) and not re.match(
            r"^[a-zA-Z]:[\\/]", raw
        ):
            return None

        root = root_dir if root_dir is not None else self.root_dir
        if root is None:
            root = md_path.parent
        try:
            root_path = Path(root).resolve()
            candidate = Path(raw)
            if candidate.is_absolute():
                resolved = candidate.resolve()
            else:
                resolved = (md_path.parent / candidate).resolve()
            norm_root = os.path.normcase(str(root_path))
            norm_path = os.path.normcase(str(resolved))
            if not (
                norm_path == norm_root
                or norm_path.startswith(norm_root + os.sep)
            ):
                return None
            return resolved
        except (OSError, ValueError):
            return None

    def _normalize_image_filename(
        self,
        md_path: Path,
        image_rel_path: str,
        rename_counter: int,
        rename_map: dict,
        root_dir=None,
    ):
        """
        Rename ugly/long image filenames into:

            img_000001.png

        Returns:
            (
                new_image_rel_path,
                new_image_abs_path,
                new_rename_counter,
            )
        """

        #
        # resolve original path
        #
        original_path = self._resolve_image_path(
            md_path, image_rel_path, root_dir=root_dir
        )
        if original_path is None:
            return image_rel_path, None, rename_counter

        #
        # already renamed in current markdown
        #
        if str(original_path) in rename_map:
            cached_rel_path = rename_map[str(original_path)]

            return (
                cached_rel_path,
                (md_path.parent / cached_rel_path).resolve(),
                rename_counter,
            )

        #
        # filename only
        #
        filename = original_path.stem

        #
        # keep normal filenames
        #
        # examples:
        #   chart
        #   image_01
        #   kafka_arch
        #
        if len(filename) <= 20 and re.match(
            r"^[a-zA-Z0-9_\-]+$",
            filename,
        ):
            return (
                image_rel_path,
                original_path,
                rename_counter,
            )

        #
        # generate new filename
        #
        new_filename = f"img_{rename_counter:06d}"

        #
        # preserve suffix
        #
        new_name = new_filename + original_path.suffix.lower()

        #
        # new relative path
        #
        new_rel_path = str(Path(image_rel_path).with_name(new_name)).replace("\\", "/")

        #
        # new absolute path
        #
        new_path = (md_path.parent / new_rel_path).resolve()

        #
        # avoid accidental overwrite
        #
        while new_path.exists():
            rename_counter += 1
            new_filename = f"img_{rename_counter:06d}"
            new_name = new_filename + original_path.suffix.lower()
            new_rel_path = str(Path(image_rel_path).with_name(new_name)).replace(
                "\\", "/"
            )
            new_path = (md_path.parent / new_rel_path).resolve()

        #
        # rename physical file
        #
        original_path.rename(new_path)

        #
        # cache mapping
        #
        rename_map[str(original_path)] = new_rel_path

        #
        # logging
        #
        if self.debug:
            log(
                "[OCR+] "
                f"renamed image:\n"
                f"  from: {original_path.name}\n"
                f"  to:   {new_name}"
            )

        rename_counter += 1

        return (
            new_rel_path,
            new_path,
            rename_counter,
        )

    def process_directory(
        self,
        root_dir: str,
    ):
        root = Path(root_dir).resolve()
        self.root_dir = root
        md_files = list(root.rglob("*.md"))
        for md_file in md_files:
            if self.debug:
                log(f"[OCR+] processing: {md_file}")
            try:
                self.process_markdown_file(md_file)
                self.stats["md_files"] += 1

            except Exception as e:
                log(f"\n[OCR+] ERROR: {md_file} -> {e}")
                print(traceback.format_exc())
        if self.debug:
            print()
            print("=" * 60)
            print("OCR SUMMARY")
            print("=" * 60)
            for k, v in self.stats.items():
                print(f"{k}: {v}")
            print("=" * 60)
            print()
        else:
            builtins.print(
                "\r                                               ",
                end="",
                flush=True,
            )
            builtins.print(
                "\r",
                end="",
                flush=True,
            )
            log(
                f"[OCR+] processed {self.stats['md_files']} files {self.stats['images_total']} images, need OCR {self.stats['images_meaningful'] - self.stats['skip_existing']} and {self.stats['ocr_generated_success']} [green]OK[/] {self.stats['ocr_generated_failed']} [bold red]failed[/]."
            )

    def process_markdown_file(
        self,
        md_path: Path,
        root_dir=None,
    ):
        rename_counter = 1
        rename_map = {}
        text = md_path.read_text(encoding="utf-8")
        lines = text.splitlines()
        new_lines = []
        modified = False

        i = 0
        while i < len(lines):
            line = lines[i]
            image_match = self.IMAGE_RE.match(line.strip())
            # normal line
            if not image_match:
                new_lines.append(line)
                i += 1
                continue

            # image line
            self.stats["images_total"] += 1
            if not self.debug:
                builtins.print(
                    f"\r..........................({self.stats['images_total']})...",
                    end="",
                    flush=True,
                )
            image_rel_path = image_match.group(2).strip()
            image_path = self._resolve_image_path(
                md_path,
                image_rel_path,
                root_dir=root_dir,
            )
            # invalid / outside-root path: keep original line untouched
            if image_path is None:
                log(f"[OCR+] rejected image path: {image_rel_path}")
                self.stats["invalid_path"] += 1
                new_lines.append(line)
                i += 1
                continue
            # image file is missing
            if not image_path.exists():
                log(f"[OCR+] missing image: {image_path.name}")
                self.stats["missing_image"] += 1
                new_lines.append(line)
                i += 1
                continue

            # normalize image filename
            (
                image_rel_path,
                image_path,
                rename_counter,
            ) = self._normalize_image_filename(
                md_path=md_path,
                image_rel_path=image_rel_path,
                rename_counter=rename_counter,
                rename_map=rename_map,
                root_dir=root_dir,
            )
            if image_path is None:
                new_lines.append(line)
                i += 1
                continue

            new_image_line = f"![{image_match.group(1)}]({image_rel_path})"
            new_lines.append(new_image_line)
            if new_image_line != line:
                modified = True

            #
            # image meaningful?
            #
            if not self._is_meaningful_image(image_path):
                if self.debug:
                    log(f"[OCR+] skip meaningless image: {image_path.name}")
                self.stats["skip_small"] += 1
                i += 1
                continue

            #
            # current image id
            #
            self.stats["images_meaningful"] += 1
            image_id = self._compute_image_id(image_path)

            #
            # parse existing OCR block
            #
            parsed = self._parse_existing_ocr_block(
                lines,
                i + 1,
            )

            # existing OCR exists
            if parsed:
                (
                    block_start,
                    block_end,
                    metadata,
                    body_lines,
                ) = parsed

                existing_id = metadata.get("id")
                if self.debug:
                    log(f"[OCR+] existing id: {existing_id}")
                #
                # case 1:
                # old OCR format
                #
                if not existing_id:
                    if self.debug:
                        log("[OCR+] upgrade old OCR block")

                    #
                    # preserve old caption
                    #
                    old_caption = "\n".join(body_lines).strip()

                    #
                    # inject upgraded block
                    #
                    new_lines.extend(
                        self._build_ocr_block(
                            image_id=image_id,
                            caption=old_caption,
                        )
                    )

                    modified = True

                    i = block_end + 1

                    continue

                #
                # case 2:
                # same image
                #
                if existing_id == image_id:
                    #
                    # keep original block
                    #
                    self.stats["skip_existing"] += 1
                    for k in range(
                        i + 1,
                        block_end + 1,
                    ):
                        new_lines.append(lines[k])

                    i = block_end + 1

                    continue

                #
                # case 3:
                # image changed
                #
                if self.debug:
                    log("[OCR+] image changed")

                #
                # skip old block
                #
                i = block_end + 1

            else:
                i += 1

            #
            # get caption
            #
            caption = self._get_or_create_caption(
                image_id=image_id,
                image_path=image_path,
            )

            #
            # inject OCR block
            #
            new_lines.extend(
                self._build_ocr_block(
                    image_id=image_id,
                    caption=caption,
                )
            )

            modified = True

        #
        # write back
        #
        if modified:
            new_text = "\n".join(new_lines)

            md_path.write_text(
                new_text,
                encoding="utf-8",
            )
            if self.debug:
                log(f"[OCR+] updated: {md_path}")

    #
    # OCR block
    #

    def _build_ocr_block(
        self,
        image_id: str,
        caption: str,
    ):
        if caption.strip() and caption != not_ocrable:
            status = "ok"
        else:
            status = "failed"

        return [
            "*[Image OCR]*",
            f"id: {image_id}",
            f"model: {self.vision_model}",
            f"status: {status}",
            "*",
            "",
            caption.strip(),
            "",
            "*[End OCR]*",
            "",
        ]

    def _parse_existing_ocr_block(
        self,
        lines,
        start_index,
    ):

        i = start_index

        #
        # skip blank
        #
        while i < len(lines):
            if lines[i].strip():
                break

            i += 1

        if i >= len(lines):
            return None

        #
        # not OCR
        #
        if not self.OCR_START_LINE_RE.match(lines[i].strip()):
            return None

        block_start = i

        metadata = {}

        body_lines = []

        i += 1

        #
        # parse metadata
        #
        while i < len(lines):
            current = lines[i].rstrip()

            #
            # metadata end
            #
            if current.strip() == "*":
                i += 1
                break
            #
            # old format:
            # body starts directly
            #
            if ":" not in current:
                break

            id_match = self.OCR_ID_RE.match(current.strip())

            if id_match:
                metadata["id"] = id_match.group(1)

            i += 1

        #
        # parse body
        #
        while i < len(lines):
            current = lines[i]

            if self.OCR_END_LINE_RE.match(current.strip()):
                block_end = i

                return (
                    block_start,
                    block_end,
                    metadata,
                    body_lines,
                )

            body_lines.append(current)

            i += 1

        return None

    #
    # caption
    #

    def _get_or_create_caption(
        self,
        image_id: str,
        image_path: Path,
    ):

        #
        # memory cache
        #
        if image_id in self.caption_cache:
            self.stats["cache_hit"] += 1
            if self.debug:
                log("[OCR+] caption cache hit")

            return self.caption_cache[image_id]

        #
        # analyze
        #
        if self.debug:
            log(f"[OCR+] analyzing: {image_path.name}")

        caption, model_name = self.vision_client.analyze_image(
            image_path=image_path,
            prompt=self.PROMPT,
        )
        if model_name:
            self.vision_model = model_name

        if not caption:
            caption = not_ocrable
            self.stats["ocr_generated_failed"] += 1
            if self.debug:
                print("[bold red]识别失败![/bold red]")
        else:
            self.stats["ocr_generated_success"] += 1
            if self.debug:
                print(f"识别成功: {caption[:30]}...")

        self.caption_cache[image_id] = caption

        return caption

    #
    # image
    #

    def _compute_image_id(
        self,
        image_path: Path,
    ) -> str:

        hasher = hashlib.sha256()

        with open(image_path, "rb") as f:
            hasher.update(f.read())

        #
        # short stable id
        #
        return hasher.hexdigest()[:16]

    def _is_meaningful_image(
        self,
        image_path: Path,
    ):

        try:
            with Image.open(image_path) as img:
                w, h = img.size

        except (
            UnidentifiedImageError,
            OSError,
        ):
            return False

        #
        # too small
        #
        if w < 120 or h < 80:
            return False

        #
        # extreme ratio
        #
        ratio = w / h

        if ratio > 10 or ratio < 0.1:
            return False

        return True
