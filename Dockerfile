FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Hugging Face Spaces runs the container as user 1000
RUN useradd --create-home --uid 1000 user
WORKDIR /home/user/app

COPY --chown=user requirements.txt .
RUN pip install -r requirements.txt

COPY --chown=user app ./app
COPY --chown=user data ./data
COPY --chown=user static ./static

USER user
EXPOSE 7860
# Keys come from the environment (Render environment variables or Space secrets), never from files in the image.
# Render tells the app which port to use in PORT; Hugging Face Spaces and local runs use 7860.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860} --ws-ping-interval 20 --ws-ping-timeout 30"]
