FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt requirements-prod.txt ./
RUN pip install --no-cache-dir -r requirements-prod.txt

COPY . .
# Static files for the Django admin (served by WhiteNoise). A throwaway key is fine for collectstatic only.
RUN SECRET_KEY=build-only DEBUG=true python manage.py collectstatic --noinput

RUN useradd --create-home app && mkdir -p /data/media && chown -R app /data /app
USER app
VOLUME /data/media
EXPOSE 8000

# Readiness probe: the container is "healthy" only once /api/health/ confirms the database answers.
# It calls the API as http://localhost:8000, so ALLOWED_HOSTS must include localhost (the compose file does).
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/api/health/', timeout=4).status == 200 else 1)"

# Apply migrations, then serve. (Scale-out: run migrations as a separate one-off job instead.)
CMD ["sh", "-c", "python manage.py migrate --noinput && gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers 3 --access-logfile -"]
