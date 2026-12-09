# Imagem base oficial do Python, versão "slim" (menor)
FROM python:3.12-slim

# Evita arquivos .pyc e garante logs sem buffer
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Cria usuário não-root para executar a aplicação com menor privilégio
RUN addgroup --system appgroup && \
    adduser --system --ingroup appgroup appuser

# Copiamos primeiro só o requirements.txt para aproveitar o cache de camadas:
# se o código mudar mas as dependências não, esta etapa não é refeita.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Agora copiamos o restante do código ajustando a posse para o usuário não-root
COPY --chown=appuser:appgroup . .

# Troca para o usuário não-root antes de expor e executar a aplicação
USER appuser

# Porta padrão utilizada pela API FastAPI
EXPOSE 8000

# Verifica periodicamente se a API está respondendo dentro do container
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

# Uvicorn é o servidor ASGI utilizado pelo FastAPI em produção
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
