FROM python:3.11-slim

WORKDIR /app

# Install system dependencies required by PyMuPDF and basic tools
RUN apt-get update && apt-get install -y \
    build-essential \
    libmupdf-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Create uploads directory
RUN mkdir -p uploads

EXPOSE 5555

CMD ["gunicorn", "--bind", "0.0.0.0:5555", "-w", "4", "app:app"]
