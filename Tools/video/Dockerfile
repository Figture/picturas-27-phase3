FROM python:3.11-slim

# ffmpeg/ffprobe isolated in the container; fontconfig + DejaVu/Noto ensure libass fallback
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fontconfig fonts-dejavu-core fonts-noto-core fonts-noto-cjk \
    && fc-cache -f \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY ./video .
COPY ./utils ./utils
RUN pip install --no-cache-dir -r ./utils/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

CMD [ "python", "-u", "video.py" ]
