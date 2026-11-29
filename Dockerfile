FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && pip cache purge 2>/dev/null || true

COPY . .

# Fail the build immediately if web_app.py has a syntax error
RUN python -m py_compile web_app.py

EXPOSE 5001

CMD ["python", "web_app.py"]
