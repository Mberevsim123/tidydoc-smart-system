FROM python:3.13-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-writer fonts-liberation fonts-crosextra-carlito \
    fonts-crosextra-caladea fonts-noto-core \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd --create-home tidydoc && mkdir -p data && chown tidydoc data
USER tidydoc
ENV PYTHONUNBUFFERED=1
EXPOSE 8000
# The web server. docker-compose.yml starts the same image again as the worker.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000 --proxy-headers"]
