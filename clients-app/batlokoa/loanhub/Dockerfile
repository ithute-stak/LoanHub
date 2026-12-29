FROM python:3.12-slim AS dependencies
COPY wheels/ /wheels/
COPY backend/requirements.txt /requirements.txt
RUN python -m pip install --no-index --only-binary=:all: --find-links=/wheels --target=/deps -r /requirements.txt

FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONPATH=/deps PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=dependencies /deps /deps
COPY backend/app/ backend/app/
COPY loanhub/gateway.py loanhub/gateway.py
USER 10001:10001
EXPOSE 8000
CMD ["python","-m","uvicorn","loanhub.gateway:create_app","--factory","--host","0.0.0.0","--port","8000","--no-proxy-headers"]
