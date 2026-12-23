FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py olx.py submit.py database.py counter.txt seen_ids.txt ./
CMD ["python", "main.py"]
