

import os
import logging
from pathlib import Path
from uuid import uuid4

import boto3
from dotenv import load_dotenv
from botocore.config import Config
from botocore.exceptions import ClientError, BotoCoreError


# ============================================================
# CARREGAR VARIÁVEIS DE AMBIENTE
# ============================================================

BASE_DIR = Path(__file__).resolve().parent

# Carrega o .env localizado na raiz do projeto.
# No Render, utiliza as variáveis configuradas no ambiente.
load_dotenv(BASE_DIR / ".env")

logger = logging.getLogger(__name__)


# ============================================================
# CONFIGURAÇÕES DO CLOUDFLARE R2
# ============================================================

R2_ACCOUNT_ID = os.getenv("R2_ACCOUNT_ID")
R2_ACCESS_KEY_ID = os.getenv("R2_ACCESS_KEY_ID")
R2_SECRET_ACCESS_KEY = os.getenv("R2_SECRET_ACCESS_KEY")
R2_BUCKET_NAME = os.getenv("R2_BUCKET_NAME")

LIMITE_IMAGEM_BYTES = 5 * 1024 * 1024  # 5 MB

EXTENSOES_PERMITIDAS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


# ============================================================
# VALIDAR CONFIGURAÇÕES
# ============================================================

def validar_configuracao_r2():

    variaveis = {
        "R2_ACCOUNT_ID": R2_ACCOUNT_ID,
        "R2_ACCESS_KEY_ID": R2_ACCESS_KEY_ID,
        "R2_SECRET_ACCESS_KEY": R2_SECRET_ACCESS_KEY,
        "R2_BUCKET_NAME": R2_BUCKET_NAME,
    }

    ausentes = [
        nome
        for nome, valor in variaveis.items()
        if not valor or not valor.strip()
    ]

    if ausentes:
        raise RuntimeError(
            "Variáveis do Cloudflare R2 ausentes: "
            + ", ".join(ausentes)
        )


# ============================================================
# CLIENTE S3 COMPATÍVEL COM CLOUDFLARE R2
# ============================================================

def obter_cliente_r2():

    validar_configuracao_r2()

    endpoint_url = (
        f"https://{R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
    )

    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=R2_ACCESS_KEY_ID,
        aws_secret_access_key=R2_SECRET_ACCESS_KEY,
        region_name="auto",
        config=Config(
            signature_version="s3v4",
            retries={
                "max_attempts": 3,
                "mode": "standard",
            },
        ),
    )


# ============================================================
# TESTAR CONEXÃO COM R2
# ============================================================

def testar_conexao_r2():

    try:

        cliente = obter_cliente_r2()

        cliente.list_objects_v2(
            Bucket=R2_BUCKET_NAME,
            MaxKeys=1,
        )

        logger.info(
            "Conexão com Cloudflare R2 estabelecida!"
        )

        logger.info(
            "Bucket acessível: %s",
            R2_BUCKET_NAME,
        )

        return True

    except (ClientError, BotoCoreError, RuntimeError) as erro:

        logger.error(
            "Falha na conexão com Cloudflare R2: %s",
            erro,
        )

        return False


# ============================================================
# VALIDAR IDENTIFICAÇÃO DO ARQUIVO
# ============================================================

def validar_identificacao(login_user, questao_id):

    if not isinstance(login_user, str) or not login_user.strip():
        raise ValueError("Login do usuário inválido.")

    if not isinstance(questao_id, str) or not questao_id.strip():
        raise ValueError("ID da questão inválido.")

    # Impede que identificadores alterem a estrutura
    # de diretórios dentro do bucket.
    for valor in (login_user, questao_id):

        if valor in {".", ".."} or "/" in valor or "\\" in valor:
            raise ValueError("Identificador inválido.")


# ============================================================
# ENVIAR IMAGEM PARA O R2
# ============================================================

def enviar_imagem_r2(
    conteudo,
    login_user,
    questao_id,
    content_type,
):

    if not isinstance(conteudo, bytes):
        raise ValueError("O conteúdo da imagem deve ser bytes.")

    if not conteudo:
        raise ValueError("A imagem está vazia.")

    if len(conteudo) > LIMITE_IMAGEM_BYTES:
        raise ValueError(
            "A imagem ultrapassa o limite de 5 MB."
        )

    if content_type not in EXTENSOES_PERMITIDAS:
        raise ValueError(
            "Formato não permitido. "
            "Utilize JPEG, PNG ou WebP."
        )

    validar_identificacao(login_user, questao_id)

    extensao = EXTENSOES_PERMITIDAS[content_type]

    nome_arquivo = f"{uuid4().hex}{extensao}"

    chave = (
        f"usuarios/{login_user}/"
        f"questoes/{questao_id}/"
        f"{nome_arquivo}"
    )

    cliente = obter_cliente_r2()

    cliente.put_object(
        Bucket=R2_BUCKET_NAME,
        Key=chave,
        Body=conteudo,
        ContentType=content_type,
    )

    logger.info(
        "Imagem enviada ao R2. Questão: %s",
        questao_id,
    )

    return chave


# ============================================================
# RECUPERAR IMAGEM DO R2
# ============================================================

def obter_imagem_r2(chave):

    if not isinstance(chave, str) or not chave.strip():
        raise ValueError("A chave da imagem é obrigatória.")

    cliente = obter_cliente_r2()

    resposta = cliente.get_object(
        Bucket=R2_BUCKET_NAME,
        Key=chave,
    )

    try:
        conteudo = resposta["Body"].read()
    finally:
        resposta["Body"].close()

    return conteudo


# ============================================================
# EXCLUIR IMAGEM DO R2
# ============================================================

def excluir_imagem_r2(chave):

    if not isinstance(chave, str) or not chave.strip():
        raise ValueError("A chave da imagem é obrigatória.")

    cliente = obter_cliente_r2()

    cliente.delete_object(
        Bucket=R2_BUCKET_NAME,
        Key=chave,
    )

    logger.info(
        "Imagem excluída do R2: %s",
        chave,
    )

    return True
