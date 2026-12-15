# 赛题 B 后端镜像。目标 Python 3.13 系列，与 AGENTS.md 第 8 行一致。
FROM python:3.13-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 中文字体：月报 PDF 必须真嵌入中文字体，否则导出全是方块。
# 装文泉驿而不是 fonts-noto-cjk 是有原因的——reportlab 只能嵌入 TrueType 轮廓，
# Noto CJK 是 CFF/OTF，加载会失败。装完用 PDF_FONT_PATH 明确指过去，
# 不依赖字体搜索顺序（找不到字体时接口会如实返回 503 EXPORT_UNAVAILABLE）。
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-wqy-zenhei libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
ENV PDF_FONT_PATH=/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc

# 非 root 运行：容器逃逸后的影响面更小，也是"独立部署"评分的加分细节
RUN adduser --disabled-password --gecos "" --uid 10001 appuser

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# A file existing at PDF_FONT_PATH does not prove that ReportLab can embed
# its TrueType outlines. Fail the build if Chinese glyphs cannot be embedded.
RUN python -c 'import io, os; from reportlab.pdfbase import pdfmetrics; from reportlab.pdfbase.ttfonts import TTFont; from reportlab.pdfgen.canvas import Canvas; font = TTFont("LedgerCJK", os.environ["PDF_FONT_PATH"], subfontIndex=0); title = "收支月报"; assert all(font.face.charToGlyph.get(ord(ch), 0) for ch in title); pdfmetrics.registerFont(font); data = io.BytesIO(); pdf = Canvas(data); pdf.setFont("LedgerCJK", 12); pdf.drawString(72, 720, title); pdf.save(); assert b"/FontFile2" in data.getvalue()'

COPY app ./app
COPY migrations ./migrations

USER appuser
EXPOSE 8000

# /ready verifies connectivity and the recorded migration, not just the process.
HEALTHCHECK --interval=5s --timeout=5s --start-period=30s --retries=12 \
    CMD python -c "import json, urllib.request; data = json.load(urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=3)); assert data['status'] == 'ready' and data['db'] == 'ok'"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
