FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt gunicorn==25.3.0 \
    && adduser --system --group --no-create-home podarok
COPY manage.py ./
COPY podarok ./podarok
RUN mkdir staticfiles && chown podarok:podarok staticfiles
USER podarok
CMD ["gunicorn", "podarok.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "2", "--timeout", "30"]
