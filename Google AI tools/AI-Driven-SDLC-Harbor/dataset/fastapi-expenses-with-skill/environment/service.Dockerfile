# Starter container definition for the Expense Tracker API (needs production hardening)
FROM python:latest

WORKDIR /app
ENV APP_SECRET=dev-secret-change-me
ENV DEBUG=true

COPY requirements.txt /app/requirements.txt
RUN pip install -r /app/requirements.txt
COPY app/ /app/app/
COPY receipts/ /app/receipts/

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]
