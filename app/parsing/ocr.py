"""PaddleOCR 封装（03 §2）：懒加载单例，文本行 + 置信度 + 框坐标。

模型权重首次调用时下载到 ~/.paddlex；生产环境预置到镜像或挂载卷。
版面分析（PP-StructureV3 figure 区域）为可选增强：v1 文本路径已验证，
photo 检测默认走版面先验 + 人脸判定（photo_detect），版面区域可注入以提升精度。
"""
from importlib.util import find_spec
import os
from pathlib import Path
import threading
import logging

from app.core.config import get_settings
from app.parsing.reading_order import by_columns

_lock = threading.Lock()
_ocr = None
_ocr_kind = "paddle"
_rapid = None
_rapid_lock = threading.Lock()
_layout_unavailable = False
logger = logging.getLogger(__name__)

DISABLE_MODEL_SOURCE_CHECK = True  # 跳过 paddle 对外网模型源的连通性检查


def _cached_paddle_model(name):
    cache = Path(os.environ.get("PADDLE_PDX_CACHE_HOME", Path.home() / ".paddlex"))
    folder = cache / "official_models" / name
    if (folder / "inference.yml").is_file() and (folder / "inference.pdiparams").is_file():
        return str(folder)
    return None


def _get_ocr():
    global _ocr, _ocr_kind
    if _ocr is None:
        with _lock:
            if _ocr is None:
                os.environ.setdefault("DISABLE_MODEL_SOURCE_CHECK", "True")
                try:
                    from paddleocr import PaddleOCR

                    _ocr = PaddleOCR(
                        text_detection_model_dir=_cached_paddle_model("PP-OCRv5_server_det"),
                        text_recognition_model_name="PP-OCRv5_server_rec",
                        text_recognition_model_dir=_cached_paddle_model("PP-OCRv5_server_rec"),
                        cpu_threads=get_settings().resume_ocr_cpu_threads,
                        use_doc_orientation_classify=False,
                        use_doc_unwarping=False,
                        use_textline_orientation=False,
                    )
                except (ImportError, ModuleNotFoundError):
                    _ocr = _get_rapid()
                    _ocr_kind = "rapid"
                    logger.info("PaddleOCR unavailable; using RapidOCR ONNX fallback")
    return _ocr


def _get_rapid():
    global _rapid
    with _rapid_lock:
        if _rapid is None:
            from rapidocr import RapidOCR

            models = Path(find_spec("rapidocr").origin).parent / "models"
            det, = models.glob("PP-OCRv6_det_small.onnx")
            rec, = models.glob("PP-OCRv6_rec_small.onnx")
            cls, = models.glob("ch_ppocr_mobile_v2.0_cls_mobile.onnx")
            _rapid = RapidOCR(params={
                "Global.use_cls": False,
                "EngineConfig.onnxruntime.intra_op_num_threads": get_settings().resume_ocr_cpu_threads,
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                "Det.model_path": str(det),
                "Rec.model_path": str(rec),
                "Cls.model_path": str(cls),
            })
        return _rapid


def _rapid_lines(result):
    return (list(result.txts) if result.txts is not None else [],
            list(result.scores) if result.scores is not None else [],
            list(result.boxes) if result.boxes is not None else [])


def ocr_page(image_path: str) -> dict:
    """识别单页并保留原始置信度、坐标与运行引擎。"""
    engine = _get_ocr()
    used = _ocr_kind
    if used == "rapid":
        texts, scores, polys = _rapid_lines(engine(image_path))
    else:
        try:
            outputs = engine.predict(image_path)
            result = outputs[0] if outputs else {}
            texts, scores, polys = (result.get(key, []) for key in ("rec_texts", "rec_scores", "rec_polys"))
        except MemoryError:
            logger.warning("OCR 推理内存不足，本页改用离线备用引擎")
            try:
                texts, scores, polys = _rapid_lines(_get_rapid()(image_path))
                used = "rapid"
            except (ImportError, OSError, RuntimeError, ValueError):
                # 保留 MemoryError，让整页渲染的原分辨率降级路径继续接手。
                raise MemoryError("OCR 主、备路径均未完成") from None
    lines = []
    for text, score, poly in zip(texts, scores, polys):
        xs = [float(p[0]) for p in poly]
        ys = [float(p[1]) for p in poly]
        lines.append(
            {
                "text": str(text),
                "score": float(score),
                "bbox": [
                    round(min(xs), 1),
                    round(min(ys), 1),
                    round(max(xs), 1),
                    round(max(ys), 1),
                ],
            }
        )
    # 阅读顺序：按 y 主序、x 副序（多栏恢复 v1 为线性排序，双栏简历单独评估项）
    img = _peek_image_size(image_path)
    lines = by_columns(lines, img[0])
    return {"lines": lines, "page_w": img[0], "page_h": img[1], "engine": used}


def _peek_image_size(path: str) -> tuple[int, int]:
    from PIL import Image

    with Image.open(path) as im:
        return im.size


# ========= 版面分析（PP-DocLayout）：figure/image 区域 → 照片检测候选 =========
_layout_model = None
_layout_lock = threading.Lock()


def get_layout_regions(image_path: str) -> list[dict]:
    """版面区域：[{label, score, bbox}]。image/figure 标签为照片检测候选。

    独立模型（PP-DocLayout_plus-L），不引入 PPStructureV3 全家桶。
    首次调用下载权重至 ~/.paddlex。
    """
    global _layout_model, _layout_unavailable
    if _layout_unavailable:
        return []
    if _layout_model is None:
        with _layout_lock:
            if _layout_model is None and not _layout_unavailable:
                try:
                    os.environ.setdefault("DISABLE_MODEL_SOURCE_CHECK", "True")
                    from paddlex import create_model
                    from paddlex.inference.utils.pp_option import PaddlePredictorOption

                    options = PaddlePredictorOption(cpu_threads=get_settings().resume_ocr_cpu_threads)
                    model = "PP-DocLayout_plus-L"
                    _layout_model = create_model(model, model_dir=_cached_paddle_model(model), pp_option=options)
                except (ImportError, ModuleNotFoundError, OSError, RuntimeError):
                    _layout_unavailable = True
                    logger.warning("PaddleX layout model unavailable; using OCR and geometry fallback")
                    return []
    try:
        results = list(_layout_model.predict(image_path))
    except (OSError, RuntimeError, ValueError, MemoryError):
        logger.warning("版面检测失败，本页使用几何头像检测")
        return []
    if not results:
        return []
    r0 = results[0]
    boxes = r0["boxes"] if isinstance(r0, dict) and "boxes" in r0 else getattr(r0, "boxes", [])
    if boxes is None:
        return []
    out = []
    for b in boxes:
        bb = b.get("bbox", b.get("coordinate", []))
        out.append(
            {
                "label": b.get("label", "unknown"),
                "score": float(b.get("score", 0)),
                "bbox": [float(v) for v in bb],
            }
        )
    return out


def figure_candidates(image_path: str) -> list[list[float]]:
    """版面 image 区域候选框（照片检测输入）。"""
    return [r["bbox"] for r in get_layout_regions(image_path) if r["label"] in ("image", "figure")]
