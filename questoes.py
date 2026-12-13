import asyncio
import logging
from io import BytesIO

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ConversationHandler

from copy import deepcopy
from uuid import uuid4

from gerador_pdf import (
    gerar_pdf_erros as construir_pdf_erros,
    gerar_pdf_resolucao as construir_pdf_resolucao,
)

from repositorio import (
    salvar_comentario_personalizado,
    obter_comentario_personalizado,
    salvar_desempenho,
    salvar_imagem_personalizada,
    obter_imagem_personalizada,
)

from armazenamento_r2 import (
    enviar_imagem_r2,
    obter_imagem_r2,
    excluir_imagem_r2,
)


AGUARDANDO_COMENTARIO = 1
AGUARDANDO_IMAGEM = 2


# ============================================================
# RESUMIR ENUNCIADO
# ============================================================

def resumir_enunciado(enunciado, limite=400):
    """
    Retorna o início do enunciado para o resumo de erros.
    """

    if not enunciado:
        return ""

    resumo = enunciado.strip().split("\n\n")[0].strip()

    if len(resumo) > limite:
        resumo = resumo[:limite].rsplit(" ", 1)[0] + "..."

    return resumo


# ============================================================
# INICIAR DESEMPENHO
# ============================================================

def iniciar_desempenho(context):
    """Reinicia os dados de desempenho do questionário."""

    context.user_data["desempenho"] = {
        "total": 0,
        "acertos": 0,
        "erros": 0,
        "questoes_erradas": [],
    }

    # Identifica esta execução do bloco para evitar registros duplicados.
    context.user_data["tentativa_id"] = str(uuid4())

    context.user_data["aguardando_salvamento"] = False
    context.user_data["questionario_finalizado"] = False


# ============================================================
# MONTAR COMENTÁRIO DA QUESTÃO
# ============================================================

def montar_comentario(
    questao,
    alternativa_marcada,
    gabarito,
    comentario_personalizado=None,
):

    partes = []

    analise = questao.get("analise_alternativas", {})
    comentario_original = questao.get("comentario", "")
    fixacao = questao.get("fixacao", "")

    # O comentário personalizado substitui somente o comentário principal.
    comentario = (
        comentario_personalizado
        if comentario_personalizado
        else comentario_original
    )

    if isinstance(analise, dict) and analise:

        if alternativa_marcada == gabarito:
            partes.append("💡 COMENTÁRIO DA QUESTÃO")
        else:
            partes.append(
                f"🎯 POR QUE A ALTERNATIVA {gabarito} "
                f"ESTÁ CORRETA?"
            )

        partes.append(
            comentario
            or "Não há comentário cadastrado para esta questão."
        )

        partes.append("📚 ANÁLISE DAS ALTERNATIVAS")

        alternativas = questao.get("alternativas", {})

        for letra, texto_alternativa in alternativas.items():

            dados = analise.get(letra, {})

            if letra == gabarito:
                simbolo, status = "🟢", "Correta"
            else:
                simbolo, status = "🔴", "Incorreta"

            explicacao = ""

            if isinstance(dados, dict):
                explicacao = dados.get("comentario", "")

            partes.append(
                f"{simbolo} {letra}) {status}\n"
                f"{explicacao or texto_alternativa}"
            )

        if fixacao:
            partes.append(
                f"🧠 FIXAÇÃO PARA A PROVA\n{fixacao}"
            )

        return "\n\n".join(partes)

    # Formato para questões sem análise individual das alternativas.
    partes.append("📖 COMENTÁRIO")

    partes.append(
        comentario
        or "Não há comentário cadastrado para esta questão."
    )

    if fixacao:
        partes.append(
            f"🧠 FIXAÇÃO PARA A PROVA\n{fixacao}"
        )

    return "\n\n".join(partes)


# ============================================================
# TECLADO VOLTAR AO INÍCIO
# ============================================================

def montar_teclado_voltar_inicio():
    """Cria o botão para retornar ao menu principal do bot."""

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "🏠 Voltar ao Início",
                callback_data="inicio",
            )
        ]
    ])


# ============================================================
# CONFIRMAÇÃO DE ENCERRAMENTO DO BLOCO
# ============================================================

def montar_teclado_confirmar_encerramento():
    """Exibe as opções para confirmar ou cancelar o encerramento."""

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "✅ Sim, encerrar bloco",
                callback_data="bloco:encerrar_confirmado",
            )
        ],
        [
            InlineKeyboardButton(
                "❌ Não, continuar respondendo",
                callback_data="bloco:continuar",
            )
        ],
    ])


async def solicitar_confirmacao_encerramento(update, context):
    """Solicita confirmação antes de encerrar um bloco em andamento."""

    consulta = update.callback_query
    await consulta.answer()

    if context.user_data.get("questionario_finalizado"):

        await consulta.message.reply_text(
            "Este bloco já foi concluído.",
            reply_markup=montar_teclado_voltar_inicio(),
        )

        return

    await consulta.message.reply_text(
        "⚠️ ENCERRAR BLOCO DE QUESTÕES?\n\n"
        "Se você encerrar agora, o bloco será interrompido "
        "e o resultado parcial não será registrado como "
        "um bloco concluído.\n\n"
        "Deseja realmente sair?",
        reply_markup=montar_teclado_confirmar_encerramento(),
    )


async def confirmar_encerramento_bloco(update, context):
    """Encerra a tentativa atual sem salvar desempenho parcial."""

    consulta = update.callback_query
    await consulta.answer()

    # Remove somente os dados relacionados ao questionário.
    chaves_questionario = [
        "questoes",
        "indice_questao",
        "desempenho",
        "tentativa_id",
        "aguardando_salvamento",
        "questionario_finalizado",
        "respondida",
        "questao_atual_id",
        "questao_login_user",
        "disciplina",
        "topico",
        "assunto",
        "bloco_atual",
    ]

    for chave in chaves_questionario:
        context.user_data.pop(chave, None)

    await consulta.edit_message_reply_markup(reply_markup=None)

    await consulta.message.reply_text(
        "✅ BLOCO ENCERRADO!\n\n"
        "Seu resultado parcial não foi salvo como bloco concluído.\n"
        "Você pode retornar ao menu inicial.",
        reply_markup=montar_teclado_voltar_inicio(),
    )


async def cancelar_encerramento_bloco(update, context):
    """Cancela o encerramento e mantém a questão atual."""

    consulta = update.callback_query

    await consulta.answer(
        "Você continuará respondendo."
    )

    await consulta.edit_message_reply_markup(
        reply_markup=None
    )

    await consulta.message.reply_text(
        "▶️ Vamos continuar de onde você parou."
    )


# ============================================================
# MONTAR TECLADO DE FINALIZAÇÃO
# ============================================================

def montar_teclado_finalizacao(
    questoes_erradas,
    permitir_salvamento=True,
):
    """
    Monta os botões exibidos ao finalizar o questionário.

    O botão do PDF é independente do salvamento de desempenho.
    """

    botoes = []

    # Só apresenta o PDF quando existem questões erradas.
    if questoes_erradas:

        botoes.append([
            InlineKeyboardButton(
                "📄 Gerar PDF das Questões Erradas",
                callback_data="erros:pdf",
            )
        ])

    # Os botões de salvamento continuam disponíveis
    # somente quando o usuário está autenticado.
    if permitir_salvamento:

        botoes.append([
            InlineKeyboardButton(
                "✅ Sim, salvar desempenho",
                callback_data="desempenho:salvar",
            )
        ])

        botoes.append([
            InlineKeyboardButton(
                "❌ Não, obrigado",
                callback_data="desempenho:nao_salvar",
            )
        ])

    botoes.append([
        InlineKeyboardButton(
            "🏠 Voltar ao Início",
            callback_data="inicio",
        )
    ])

    return InlineKeyboardMarkup(botoes)


# ============================================================
# EXIBIR QUESTÃO COM OU SEM IMAGEM
# ============================================================

async def exibir_questao(mensagem, context):

    lista_questoes = context.user_data.get("questoes", [])
    indice = context.user_data.get("indice_questao", 0)

    # --------------------------------------------------------
    # FINALIZAR QUESTIONÁRIO
    # --------------------------------------------------------

    if indice >= len(lista_questoes):

        # Evita exibir a finalização novamente caso um botão antigo seja acionado.
        if context.user_data.get("questionario_finalizado"):
            return

        desempenho = context.user_data.get("desempenho", {})

        total = desempenho.get("total", 0)
        acertos = desempenho.get("acertos", 0)
        erros = desempenho.get("erros", 0)

        porcentagem = acertos / total * 100 if total else 0

        texto = (
            "🎉 QUESTIONÁRIO FINALIZADO!\n\n"
            f"📚 Conteúdo: "
            f"{context.user_data.get('assunto', 'Geral')}\n\n"
            f"📝 Questões respondidas: {total}\n"
            f"✅ Acertos: {acertos}\n"
            f"❌ Erros: {erros}\n"
            f"🎯 Aproveitamento: {porcentagem:.2f}%"
        )

        # Marca a finalização antes de enviar mensagens.
        context.user_data["questionario_finalizado"] = True

        # Apresenta as questões erradas.
        questoes_erradas = desempenho.get("questoes_erradas", [])

        if questoes_erradas:

            await mensagem.reply_text(
                "❌ QUESTÕES QUE VOCÊ ERROU:"
            )

            for item in questoes_erradas:

                texto_erro = (
                    f"Questão {item['numero']}\n\n"
                    f"{resumir_enunciado(item.get('enunciado', ''))}\n\n"
                    f"Você marcou: {item['marcada']}\n"
                    f"Gabarito: {item['gabarito']}"
                )

                limite = 3500

                for inicio in range(0, len(texto_erro), limite):

                    await mensagem.reply_text(
                        texto_erro[inicio:inicio + limite]
                    )

        else:

            await mensagem.reply_text(
                "🏆 Parabéns! Você não errou nenhuma questão."
            )

        # Verifica se existe usuário autenticado.
        usuario = context.user_data.get("usuario", {})
        login_user = usuario.get("login")

        # Monta o teclado de finalização.
        teclado_finalizacao = montar_teclado_finalizacao(
            questoes_erradas=questoes_erradas,
            permitir_salvamento=bool(login_user and total > 0),
        )

        # ----------------------------------------------------
        # USUÁRIO AUTENTICADO
        # ----------------------------------------------------

        if login_user and total > 0:

            context.user_data["aguardando_salvamento"] = True

            await mensagem.reply_text(
                texto + "\n\n"
                "📊 Deseja salvar o resultado deste bloco "
                "no seu Painel de Desempenho?\n\n"
                "Você também pode gerar um PDF das questões erradas.",
                reply_markup=teclado_finalizacao,
            )

        # ----------------------------------------------------
        # USUÁRIO NÃO AUTENTICADO
        # ----------------------------------------------------

        else:

            await mensagem.reply_text(
                texto + "\n\n"
                "⚠️ Faça login para salvar seu desempenho no painel.\n\n"
                "Você pode gerar o PDF das questões erradas "
                "sem precisar salvar o resultado.",
                reply_markup=teclado_finalizacao,
            )

        return

    # --------------------------------------------------------
    # CARREGAR QUESTÃO
    # --------------------------------------------------------

    questao = lista_questoes[indice]

    alternativas = questao.get("alternativas", {})

    usuario = context.user_data.get("usuario", {})
    login_user = usuario.get("login")

    # Guarda os dados para permitir a edição do comentário.
    context.user_data["questao_atual_id"] = str(questao["_id"])
    context.user_data["questao_login_user"] = login_user

    context.user_data["respondida"] = False

    # --------------------------------------------------------
    # VERIFICAR SE A QUESTÃO POSSUI IMAGEM
    # --------------------------------------------------------

    telegram_config = questao.get("telegram_config", {})

    possui_imagem = telegram_config.get("possui_imagem", False)
    imagem_url = telegram_config.get("imagem_url")

    possui_imagem = bool(possui_imagem and imagem_url)

    # --------------------------------------------------------
    # MONTAR ENUNCIADO
    # --------------------------------------------------------

    orientacao_imagem = ""

    if possui_imagem:

        orientacao_imagem = (
            "📷 Para responder à questão, veja a imagem acima.\n\n"
        )

    texto = (
        f"📚 {questao.get('assunto', context.user_data.get('assunto', ''))}\n\n"
        f"🧠 Questão {indice + 1} de {len(lista_questoes)}\n\n"
        f"{orientacao_imagem}"
        f"{questao.get('enunciado', '')}\n\n"
    )

    # --------------------------------------------------------
    # MONTAR ALTERNATIVAS E BOTÕES
    # --------------------------------------------------------

    botoes = []

    for letra, alternativa in alternativas.items():

        texto += f"{letra}) {alternativa}\n\n"

        botoes.append([
            InlineKeyboardButton(
                letra,
                callback_data=f"responder:{letra}",
            )
        ])

    texto += "👇 Escolha uma alternativa:"

    teclado = InlineKeyboardMarkup(botoes)

    # --------------------------------------------------------
    # ENVIAR IMAGEM, SE EXISTIR
    # --------------------------------------------------------

    if possui_imagem:

        try:

            await mensagem.reply_photo(
                photo=imagem_url
            )

        except Exception:

            logging.exception(
                "Não foi possível enviar a imagem da questão %s",
                questao.get("_id"),
            )

            await mensagem.reply_text(
                "⚠️ Não foi possível carregar a imagem desta questão. "
                "Confira o enunciado abaixo e responda normalmente."
            )

    # --------------------------------------------------------
    # ENVIAR ENUNCIADO, ALTERNATIVAS E BOTÕES
    # --------------------------------------------------------

    await mensagem.reply_text(
        texto,
        reply_markup=teclado,
    )


# ============================================================
# RESPONDER QUESTÃO
# ============================================================

async def responder(update, context):

    consulta = update.callback_query

    # Recupera os dados do usuário antes de utilizá-los.
    usuario = context.user_data.get("usuario", {})
    login_user = usuario.get("login")

    # Diagnóstico do usuário que respondeu à questão.
    print(
        "DIAGNÓSTICO TELEGRAM |",
        "telegram_id:", update.effective_user.id,
        "| chat_id:", update.effective_chat.id,
        "| login:", login_user,
    )

    # Impede que a mesma questão seja respondida mais de uma vez.
    if context.user_data.get("respondida"):

        await consulta.answer(
            "Você já respondeu esta questão.",
            show_alert=True,
        )

        return

    await consulta.answer()

    # Recupera a lista de questões e o índice da questão atual.
    lista_questoes = context.user_data.get("questoes", [])
    indice = context.user_data.get("indice_questao", 0)

    if indice >= len(lista_questoes):

        await consulta.message.reply_text(
            "Questão não encontrada. Digite /start."
        )

        return

    # Recupera a questão atual.
    questao = lista_questoes[indice]

    alternativa = consulta.data.split(":")[1].upper()

    alternativas = questao.get("alternativas", {})

    # Valida a alternativa selecionada.
    if alternativa not in alternativas:

        await consulta.answer(
            "Alternativa inválida.",
            show_alert=True,
        )

        return

    # Recupera o gabarito oficial da questão.
    gabarito = questao.get("resposta", "").upper()

    # Registra o usuário e a questão atual para editar o comentário.
    context.user_data["questao_atual_id"] = str(questao["_id"])
    context.user_data["questao_login_user"] = login_user

    # Remove os botões de alternativas após a resposta.
    await consulta.edit_message_reply_markup(
        reply_markup=None
    )

    # Inicializa ou recupera o desempenho do usuário.
    desempenho = context.user_data.setdefault(
        "desempenho",
        {
            "total": 0,
            "acertos": 0,
            "erros": 0,
            "questoes_erradas": [],
        },
    )

    context.user_data["respondida"] = True

    desempenho["total"] += 1

    # --------------------------------------------------------
    # VERIFICAR RESPOSTA
    # --------------------------------------------------------

    if alternativa == gabarito:

        resultado = "✅ RESPOSTA CORRETA!"

        desempenho["acertos"] += 1

    else:

        resultado = "❌ RESPOSTA INCORRETA!"

        desempenho["erros"] += 1

        # Cria uma cópia completa da questão para utilizar no PDF.
        questao_erro = deepcopy(questao)

        # Acrescenta os dados da resposta do usuário.
        questao_erro["numero"] = indice + 1

        questao_erro["enunciado_completo"] = questao.get(
            "enunciado", ""
        )

        questao_erro["marcada"] = alternativa

        questao_erro["gabarito"] = gabarito

        questao_erro["assunto"] = questao.get(
            "assunto",
            context.user_data.get("assunto", ""),
        )

        # Mantém a questão errada apenas na memória.
        desempenho["questoes_erradas"].append(
            questao_erro
        )

    # --------------------------------------------------------
    # BUSCAR COMENTÁRIO PERSONALIZADO
    # --------------------------------------------------------

    comentario_personalizado = ""

    if login_user:

        try:

            comentario_personalizado = obter_comentario_personalizado(
                login_user,
                str(questao["_id"]),
            )

        except Exception:

            logging.exception(
                "Erro ao buscar comentário personalizado"
            )

    # --------------------------------------------------------
    # MONTAR COMENTÁRIO DA QUESTÃO
    # --------------------------------------------------------

    comentario_formatado = montar_comentario(
        questao,
        alternativa,
        gabarito,
        comentario_personalizado=comentario_personalizado,
    )

    # --------------------------------------------------------
    # MONTAR MENSAGEM DE FEEDBACK
    # --------------------------------------------------------

    texto = (
        f"{resultado}\n\n"
        f"📝 Você marcou: {alternativa}\n"
        f"🎯 Gabarito: {gabarito}\n\n"
        f"{comentario_formatado}"
    )

    # --------------------------------------------------------
    # CRIAR BOTÕES DE NAVEGAÇÃO
    # --------------------------------------------------------

    # Monta os botões de acordo com o estado de autenticação.
    linhas_botoes = [
        [
            InlineKeyboardButton(
                "✏️ Editar meu comentário",
                callback_data="editar_comentario",
            )
        ]
    ]

    # A imagem personalizada é exclusiva de usuários autenticados.
    if login_user:
        linhas_botoes.append([
            InlineKeyboardButton(
                "🖼️ Adicionar/alterar minha imagem",
                callback_data="imagem:adicionar",
            )
        ])

    linhas_botoes.extend([
        [
            InlineKeyboardButton(
                "➡️ Próxima questão",
                callback_data="proxima",
            )
        ],
        [
            InlineKeyboardButton(
                "🏠 Voltar ao início",
                callback_data="bloco:confirmar_encerramento",
            )
        ],
    ])

    botoes = InlineKeyboardMarkup(linhas_botoes)

    # Exibe o resultado e as opções de navegação.
    await consulta.message.reply_text(
        texto,
        reply_markup=botoes,
    )

    # Recupera e apresenta a imagem privada deste usuário, se existir.
    if login_user:
        try:
            chave_imagem = await asyncio.to_thread(
                obter_imagem_personalizada,
                login_user,
                str(questao["_id"]),
            )

            if chave_imagem:
                conteudo_imagem = await asyncio.to_thread(
                    obter_imagem_r2,
                    chave_imagem,
                )

                arquivo_imagem = BytesIO(conteudo_imagem)
                arquivo_imagem.name = "minha_imagem_questao.jpg"

                await consulta.message.reply_photo(
                    photo=arquivo_imagem,
                    caption="🖼️ Sua imagem de apoio para esta questão.",
                )

        except Exception:
            logging.exception(
                "Erro ao recuperar imagem personalizada da questão %s",
                questao.get("_id"),
            )


# ============================================================
# PRÓXIMA QUESTÃO
# ============================================================

async def proxima(update, context):

    consulta = update.callback_query

    indice = context.user_data.get(
        "indice_questao", 0
    )

    questoes = context.user_data.get("questoes", [])

    respondida = context.user_data.get(
        "respondida", False
    )

    # Exige resposta antes de avançar.
    if indice < len(questoes) and not respondida:

        await consulta.answer(
            "Responda à questão antes de avançar.",
            show_alert=True,
        )

        return

    await consulta.answer()

    if indice < len(questoes) and respondida:

        context.user_data["indice_questao"] += 1

        context.user_data["respondida"] = False

    await exibir_questao(
        consulta.message,
        context,
    )


# ============================================================
# INICIAR EDIÇÃO DE COMENTÁRIO
# ============================================================

async def iniciar_edicao_comentario(update, context):

    consulta = update.callback_query

    await consulta.answer()

    # Confirma que existe uma questão selecionada.
    if not context.user_data.get("questao_atual_id"):

        await consulta.message.reply_text(
            "Não foi possível identificar a questão. "
            "Responda à questão novamente e tente editar o comentário."
        )

        return ConversationHandler.END

    # Confirma que o usuário está identificado.
    usuario = context.user_data.get("usuario", {})

    login_user = usuario.get("login")

    if not login_user:

        await consulta.message.reply_text(
            "Sua sessão não foi identificada. "
            "Faça login novamente para editar seu comentário."
        )

        return ConversationHandler.END

    context.user_data["aguardando_comentario_personalizado"] = True

    await consulta.message.reply_text(
        "✏️ EDITAR MEU COMENTÁRIO\n\n"
        "Digite seu comentário personalizado "
        "(máximo de 1200 caracteres).\n\n"
        "Ele será salvo somente para sua conta e não substituirá "
        "o comentário original da questão.\n\n"
        "Para cancelar, envie /cancelar."
    )

    return AGUARDANDO_COMENTARIO


# ============================================================
# RECEBER COMENTÁRIO PERSONALIZADO
# ============================================================

async def receber_comentario_personalizado(update, context):

    mensagem = update.message

    print(
        "DIAGNÓSTICO COMENTÁRIO |",
        "telegram_id:", update.effective_user.id,
        "| chat_id:", update.effective_chat.id,
        "| login:", context.user_data.get("usuario", {}).get("login"),
        "| login da questão:", context.user_data.get("questao_login_user"),
    )

    if not mensagem or not mensagem.text:

        await update.effective_message.reply_text(
            "Envie o comentário como texto, com até 1200 caracteres."
        )

        return AGUARDANDO_COMENTARIO

    comentario = mensagem.text.strip()

    if not comentario:

        await mensagem.reply_text(
            "O comentário não pode ficar vazio. Digite novamente."
        )

        return AGUARDANDO_COMENTARIO

    if len(comentario) > 1200:

        await mensagem.reply_text(
            f"Seu comentário tem {len(comentario)} caracteres. "
            "O limite é de 1200. Envie uma versão menor."
        )

        return AGUARDANDO_COMENTARIO

    login_user = context.user_data.get("questao_login_user")

    id_questao = context.user_data.get("questao_atual_id")

    if not login_user or not id_questao:

        context.user_data["aguardando_comentario_personalizado"] = False

        await mensagem.reply_text(
            "Não foi possível identificar o usuário ou a questão. "
            "Abra a questão novamente e tente outra vez."
        )

        return ConversationHandler.END

    try:

        salvo = salvar_comentario_personalizado(
            login_user,
            id_questao,
            comentario,
        )

    except Exception:

        logging.exception(
            "Erro ao salvar comentário personalizado"
        )

        await mensagem.reply_text(
            "Ocorreu um erro ao salvar o comentário. "
            "Tente novamente mais tarde."
        )

        return AGUARDANDO_COMENTARIO

    if salvo:

        context.user_data["aguardando_comentario_personalizado"] = False

        await mensagem.reply_text(
            "✅ Comentário personalizado salvo no MongoDB!\n\n"
            "Ele será utilizado na correção desta questão para sua conta."
        )

        return ConversationHandler.END

    await mensagem.reply_text(
        "Não foi possível encontrar a questão para salvar o comentário. "
        "Confira se ela pertence à sua conta e tente novamente."
    )

    return AGUARDANDO_COMENTARIO


# ============================================================
# CANCELAR EDIÇÃO DE COMENTÁRIO
# ============================================================

async def cancelar_edicao_comentario(update, context):

    context.user_data["aguardando_comentario_personalizado"] = False

    await update.effective_message.reply_text(
        "Edição do comentário cancelada."
    )

    return ConversationHandler.END


# ============================================================
# GERAR PDF DAS QUESTÕES ERRADAS
# ============================================================

async def gerar_pdf_erros_callback(update, context):
    """
    Gera o Caderno de Erros diretamente a partir dos dados
    mantidos na memória do usuário.

    Não grava questões nem arquivos PDF no MongoDB.
    """

    consulta = update.callback_query

    await consulta.answer()

    desempenho = context.user_data.get(
        "desempenho", {}
    )

    questoes_erradas = desempenho.get(
        "questoes_erradas", []
    )

    # --------------------------------------------------------
    # VERIFICAR SE EXISTEM QUESTÕES ERRADAS
    # --------------------------------------------------------

    if not questoes_erradas:

        await consulta.message.reply_text(
            "🏆 Você não possui questões erradas neste bloco."
        )

        return

    # --------------------------------------------------------
    # VERIFICAR SE O QUESTIONÁRIO FOI FINALIZADO
    # --------------------------------------------------------

    if not context.user_data.get("questionario_finalizado"):

        await consulta.message.reply_text(
            "⚠️ Finalize o questionário antes de gerar o PDF."
        )

        return

    # --------------------------------------------------------
    # RECUPERAR DESEMPENHO
    # --------------------------------------------------------

    total = desempenho.get("total", 0)
    acertos = desempenho.get("acertos", 0)
    erros = desempenho.get("erros", 0)

    percentual = round(
        (acertos / total) * 100,
        1,
    ) if total else 0

    # --------------------------------------------------------
    # ORGANIZAR DADOS PARA O GERADOR DE PDF
    # --------------------------------------------------------

    dados_pdf = {
        "disciplina": context.user_data.get(
            "disciplina",
            "Não informada",
        ),

        "topico": context.user_data.get(
            "topico",
            "Não informado",
        ),

        "assunto": context.user_data.get(
            "assunto",
            "Não informado",
        ),

        "bloco": context.user_data.get(
            "bloco_atual",
            1,
        ),

        "desempenho": {
            "total": total,
            "acertos": acertos,
            "erros": erros,
            "percentual": percentual,
        },

        "questoes_erradas": questoes_erradas,
    }

    mensagem = None

    try:

        # ----------------------------------------------------
        # AVISAR QUE O PDF ESTÁ SENDO GERADO
        # ----------------------------------------------------

        mensagem = await consulta.message.reply_text(
            "📄 Preparando seu Caderno de Erros...\n\n"
            "Aguarde enquanto organizo as questões e gero o PDF."
        )

        # ----------------------------------------------------
        # GERAR PDF SEM BLOQUEAR O BOT
        # ----------------------------------------------------

        arquivo_pdf = await asyncio.to_thread(
            construir_pdf_erros,
            dados_pdf,
        )

        arquivo_pdf.seek(0)

        arquivo_pdf.name = "caderno_de_erros.pdf"

        # ----------------------------------------------------
        # ENVIAR PDF PELO TELEGRAM
        # ----------------------------------------------------

        await consulta.message.reply_document(
            document=arquivo_pdf,
            filename="caderno_de_erros.pdf",
            caption=(
                "📚 CADERNO DE ERROS GERADO!\n\n"
                f"Disciplina: {dados_pdf['disciplina']}\n"
                f"Assunto: {dados_pdf['assunto']}\n"
                f"Questões erradas: {erros}\n"
                f"Aproveitamento: {percentual}%\n\n"
                "Utilize este material para revisar seus erros."
            ),
        )

        # Remove a mensagem de preparação.
        if mensagem:
            await mensagem.delete()

    except Exception:

        logging.exception(
            "Erro ao gerar ou enviar o Caderno de Erros."
        )

        await consulta.message.reply_text(
            "❌ Não foi possível gerar seu Caderno de Erros.\n\n"
            "Tente novamente. Se o problema persistir, "
            "verifique os registros de erro do aplicativo."
        )


# ============================================================
# NOVO PDF — RESOLUÇÃO DE QUESTÕES
# ============================================================

async def gerar_pdf_resolucao_callback(update, context):
    """
    Gera um PDF de resolução sem iniciar o questionário.

    Recebe callback_data no formato:
        resolucao:bloco:N

    Utiliza a lista completa de questões do assunto, armazenada
    em context.user_data["todas_questoes"].

    Não altera:
    - O bloco atual do questionário;
    - O índice da questão;
    - O desempenho;
    - O resultado do usuário.
    """

    consulta = update.callback_query

    await consulta.answer()

    # --------------------------------------------------------
    # IDENTIFICAR O BLOCO SELECIONADO
    # --------------------------------------------------------

    try:

        partes = consulta.data.split(":")

        if len(partes) != 3 or partes[0] != "resolucao":
            raise ValueError("Formato de callback inválido.")

        numero_bloco = int(partes[2])

        if numero_bloco < 1:
            raise ValueError("Número de bloco inválido.")

    except (ValueError, IndexError):

        await consulta.message.reply_text(
            "❌ Não foi possível identificar o bloco selecionado."
        )

        return

    # --------------------------------------------------------
    # RECUPERAR QUESTÕES DO ASSUNTO
    # --------------------------------------------------------

    todas_questoes = context.user_data.get(
        "todas_questoes",
        [],
    )

    if not todas_questoes:

        await consulta.message.reply_text(
            "⚠️ Não encontrei questões disponíveis para este assunto.\n\n"
            "Volte ao menu de assuntos e selecione novamente."
        )

        return

    # --------------------------------------------------------
    # CALCULAR INTERVALO DO BLOCO
    # --------------------------------------------------------

    quantidade_por_bloco = 10

    inicio = (numero_bloco - 1) * quantidade_por_bloco
    fim = inicio + quantidade_por_bloco

    questoes_bloco = todas_questoes[inicio:fim]

    if not questoes_bloco:

        await consulta.message.reply_text(
            "⚠️ O bloco selecionado não possui questões disponíveis."
        )

        return

    # --------------------------------------------------------
    # ORGANIZAR DADOS PARA O PDF
    # --------------------------------------------------------

    dados_pdf = {
        "disciplina": context.user_data.get(
            "disciplina",
            "Não informada",
        ),

        "topico": context.user_data.get(
            "topico",
            "Não informado",
        ),

        "assunto": context.user_data.get(
            "assunto",
            "Não informado",
        ),

        "bloco": numero_bloco,

        "questoes": questoes_bloco,
    }

    mensagem = None

    try:

        # ----------------------------------------------------
        # AVISAR QUE O PDF ESTÁ SENDO GERADO
        # ----------------------------------------------------

        mensagem = await consulta.message.reply_text(
            "📄 Preparando seu PDF de Resolução...\n\n"
            "Aguarde enquanto organizo as questões e gero o arquivo."
        )

        # ----------------------------------------------------
        # GERAR PDF SEM BLOQUEAR O BOT
        # ----------------------------------------------------

        arquivo_pdf = await asyncio.to_thread(
            construir_pdf_resolucao,
            dados_pdf,
        )

        arquivo_pdf.seek(0)

        nome_arquivo = f"resolucao_questoes_bloco_{numero_bloco}.pdf"

        arquivo_pdf.name = nome_arquivo

        # ----------------------------------------------------
        # ENVIAR PDF PELO TELEGRAM
        # ----------------------------------------------------

        await consulta.message.reply_document(
            document=arquivo_pdf,
            filename=nome_arquivo,
            caption=(
                "📄 PDF DE RESOLUÇÃO GERADO!\n\n"
                f"Disciplina: {dados_pdf['disciplina']}\n"
                f"Tópico: {dados_pdf['topico']}\n"
                f"Assunto: {dados_pdf['assunto']}\n"
                f"Bloco: {numero_bloco}\n"
                f"Questões: {len(questoes_bloco)}\n\n"
                "Utilize o espaço disponível para resolver e fazer anotações."
            ),
        )

        # Remove a mensagem de preparação.
        if mensagem:
            await mensagem.delete()

    except Exception:

        logging.exception(
            "Erro ao gerar ou enviar o PDF de Resolução."
        )

        await consulta.message.reply_text(
            "❌ Não foi possível gerar seu PDF de Resolução.\n\n"
            "Tente novamente. Se o problema persistir, "
            "verifique os registros de erro do aplicativo."
        )


# ============================================================
# SALVAR OU DESCARTAR O DESEMPENHO DO BLOCO
# ============================================================

async def confirmar_salvamento_desempenho(update, context):
    """Salva no MongoDB o resultado do bloco concluído."""

    consulta = update.callback_query

    await consulta.answer()

    # Impede que o mesmo resultado seja salvo mais de uma vez.
    if not context.user_data.get("aguardando_salvamento"):

        await consulta.answer(
            "Este resultado já foi processado.",
            show_alert=True,
        )

        return

    usuario = context.user_data.get("usuario", {})

    login_user = usuario.get("login")

    if not login_user:

        context.user_data["aguardando_salvamento"] = False

        await consulta.message.reply_text(
            "⚠️ Sua sessão não foi identificada. Faça login novamente."
        )

        return

    desempenho = context.user_data.get("desempenho", {})

    try:

        salvo = salvar_desempenho(
            login_user=login_user,
            tentativa_id=context.user_data.get("tentativa_id"),
            disciplina=context.user_data.get("disciplina", "Não informada"),
            topico=context.user_data.get("topico", "Não informado"),
            assunto=context.user_data.get("assunto", "Geral"),
            bloco=context.user_data.get("bloco_atual", 1),
            total=desempenho.get("total", 0),
            acertos=desempenho.get("acertos", 0),
            erros=desempenho.get("erros", 0),
        )

    except Exception:

        logging.exception(
            "Erro ao salvar desempenho do bloco"
        )

        await consulta.message.reply_text(
            "❌ Não foi possível salvar seu desempenho agora. "
            "Tente novamente mais tarde."
        )

        return

    if salvo:

        context.user_data["aguardando_salvamento"] = False

        await consulta.edit_message_reply_markup(
            reply_markup=None
        )

        await consulta.message.reply_text(
            "✅ DESEMPENHO SALVO COM SUCESSO!\n\n"
            "Seu resultado já está registrado no Painel de Desempenho.",
            reply_markup=montar_teclado_voltar_inicio(),
        )

    else:

        await consulta.message.reply_text(
            "⚠️ Não foi possível confirmar o salvamento. "
            "Verifique o banco de dados e tente novamente."
        )


async def descartar_salvamento_desempenho(update, context):
    """Encerra a confirmação sem gravar o resultado no painel."""

    consulta = update.callback_query

    await consulta.answer()

    if not context.user_data.get("aguardando_salvamento"):

        await consulta.answer(
            "Esta confirmação já foi processada.",
            show_alert=True,
        )

        return

    context.user_data["aguardando_salvamento"] = False

    await consulta.edit_message_reply_markup(
        reply_markup=None
    )

    await consulta.message.reply_text(
        "ℹ️ Resultado não salvo no Painel de Desempenho.\n\n"
        "Você pode continuar seus estudos pelo menu inicial.",
        reply_markup=montar_teclado_voltar_inicio(),
    )

# ============================================================
# IMAGEM PERSONALIZADA DA QUESTÃO — INICIAR ENVIO
# ============================================================

async def iniciar_adicao_imagem(update, context):
    """Solicita ao usuário uma imagem pessoal para a questão atual."""

    consulta = update.callback_query
    await consulta.answer()

    usuario = context.user_data.get("usuario", {})
    login_user = usuario.get("login")
    login_questao = context.user_data.get("questao_login_user")
    id_questao = context.user_data.get("questao_atual_id")

    if not login_user:
        await consulta.message.reply_text(
            "⚠️ Faça login para adicionar uma imagem personalizada."
        )
        return ConversationHandler.END

    if not id_questao or not login_questao or login_user != login_questao:
        await consulta.message.reply_text(
            "Não foi possível confirmar a questão e o usuário. "
            "Abra a questão novamente e tente adicionar a imagem."
        )
        return ConversationHandler.END

    context.user_data["imagem_login_user"] = login_user
    context.user_data["imagem_questao_id"] = id_questao

    await consulta.message.reply_text(
        "🖼️ ADICIONAR IMAGEM À QUESTÃO\n\n"
        "Envie agora a imagem que deseja guardar para esta questão.\n\n"
        "A imagem ficará privada e será exibida somente na sua conta.\n"
        "Formatos aceitos pelo Telegram: JPEG. Limite: 5 MB.\n\n"
        "Para cancelar, envie /cancelar."
    )

    return AGUARDANDO_IMAGEM


# ============================================================
# IMAGEM PERSONALIZADA DA QUESTÃO — RECEBER E SALVAR
# ============================================================

async def receber_imagem_personalizada(update, context):
    """Recebe a foto do Telegram, envia ao R2 e salva a chave no MongoDB."""

    mensagem = update.effective_message

    if not mensagem or not mensagem.photo:
        await update.effective_message.reply_text(
            "Envie a imagem como foto pelo Telegram. Para cancelar, use /cancelar."
        )
        return AGUARDANDO_IMAGEM

    usuario = context.user_data.get("usuario", {})
    login_user = usuario.get("login")
    login_salvo = context.user_data.get("imagem_login_user")
    id_questao = context.user_data.get("imagem_questao_id")

    # Impede que a imagem seja gravada em outra conta após uma troca de sessão.
    if not login_user or login_user != login_salvo or not id_questao:
        await mensagem.reply_text(
            "Sua sessão ou a questão não foi identificada. "
            "Inicie novamente a partir da questão e tente outra vez."
        )
        context.user_data.pop("imagem_login_user", None)
        context.user_data.pop("imagem_questao_id", None)
        return ConversationHandler.END

    chave_nova = None

    try:
        # O Telegram disponibiliza diferentes tamanhos; usamos a maior foto.
        foto = mensagem.photo[-1]
        arquivo_telegram = await foto.get_file()
        conteudo = bytes(await arquivo_telegram.download_as_bytearray())

        limite_bytes = 5 * 1024 * 1024

        if not conteudo:
            await mensagem.reply_text(
                "A imagem recebida está vazia. Envie outra imagem."
            )
            return AGUARDANDO_IMAGEM

        if len(conteudo) > limite_bytes:
            await mensagem.reply_text(
                "A imagem ultrapassa o limite de 5 MB. "
                "Envie uma imagem menor."
            )
            return AGUARDANDO_IMAGEM

        # Fotos enviadas como foto pelo Telegram são recebidas em JPEG.
        chave_nova = await asyncio.to_thread(
            enviar_imagem_r2,
            conteudo,
            login_user,
            id_questao,
            "image/jpeg",
        )

        # A função do repositório retorna a chave anterior, se houver.
        chave_anterior = await asyncio.to_thread(
            salvar_imagem_personalizada,
            login_user,
            id_questao,
            chave_nova,
        )

        # Depois de atualizar o MongoDB, remove a imagem antiga do R2.
        if chave_anterior and chave_anterior != chave_nova:
            try:
                await asyncio.to_thread(
                    excluir_imagem_r2,
                    chave_anterior,
                )
            except Exception:
                logging.exception(
                    "Não foi possível excluir a imagem anterior do R2: %s",
                    chave_anterior,
                )

        arquivo_preview = BytesIO(conteudo)
        arquivo_preview.name = "imagem_personalizada.jpg"

        await mensagem.reply_text(
            "✅ IMAGEM SALVA COM SUCESSO!\n\n"
            "Ela ficará vinculada somente à sua conta e a esta questão."
        )

        await mensagem.reply_photo(
            photo=arquivo_preview,
            caption="🖼️ Pré-visualização da sua imagem personalizada.",
        )

        context.user_data.pop("imagem_login_user", None)
        context.user_data.pop("imagem_questao_id", None)

        return ConversationHandler.END

    except Exception:
        logging.exception(
            "Erro ao salvar imagem personalizada. Login: %s | Questão: %s",
            login_user,
            id_questao,
        )

        # Se o envio ao R2 ocorreu, mas o salvamento no MongoDB falhou,
        # remove o arquivo novo para evitar arquivo órfão.
        if chave_nova:
            try:
                await asyncio.to_thread(
                    excluir_imagem_r2,
                    chave_nova,
                )
            except Exception:
                logging.exception(
                    "Não foi possível limpar a imagem enviada ao R2: %s",
                    chave_nova,
                )

        await mensagem.reply_text(
            "❌ Não foi possível salvar sua imagem.\n\n"
            "Tente novamente. Se o erro persistir, verifique os registros do bot."
        )

        return AGUARDANDO_IMAGEM


# ============================================================
# IMAGEM PERSONALIZADA DA QUESTÃO — CANCELAR
# ============================================================

async def cancelar_adicao_imagem(update, context):
    """Cancela o envio de imagem personalizada."""

    context.user_data.pop("imagem_login_user", None)
    context.user_data.pop("imagem_questao_id", None)

    await update.effective_message.reply_text(
        "Envio da imagem cancelado."
    )

    return ConversationHandler.END

