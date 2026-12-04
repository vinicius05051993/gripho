"""
Resumo de execucao no formato que alimenta o dashboard.

Contrato unico pra qualquer integracao: se todo pipeline gravar com o mesmo
desenho, o dashboard nao precisa saber nada sobre nenhum deles. Hoje quem usa
sao os pipelines de chatvolt, mas o mesmo contrato serve pras proximas conexoes
do gripho (crm, erp, operador logistico) - basta chamar gravar() com o proprio
integracao_id e os proprios grupos.

Grava um json por execucao (nao sobrescreve) porque o dashboard precisa de
historico - sem isso nao da pra ver tendencia nem detectar "parou de rodar".
A conversao pra parquet fica no metricas.py, pra pandas e pyarrow nao entrarem
no requirements de todo pipeline.
"""

import json
import os
import uuid
from datetime import datetime, timezone

PASTA = "resumos"
#quantos ids guardar por tipo de erro/motivo - o suficiente pra investigar, sem inchar
AMOSTRA_ERRO = 10


def _statusCode(erro):
    #aceita (chave, mensagem) ou (chave, mensagem, status_code): o status http
    #so existe quando a falha veio de uma resposta (401, 500...); timeout e
    #erro de conexao nao tem, e ai fica None
    return erro[2] if len(erro) > 2 else None


def gravar(integracao_id, integracao_nome, origem, destino, grupos,
           erros=None, ignorados=None, alertas=None, inicio=None):
    """
    grupos:    lista de dicts, um por tipo de conteudo, cada um com
               nome, origem, criar, editar, nada, excluir, ignorados
    erros:     lista de (chave, mensagem) ou (chave, mensagem, status_code) -
               o status_code e opcional pra nao quebrar quem ainda manda 2 itens
    ignorados: lista de (chave, motivo) - item que a origem nao tinha como
               entregar (404, sem corpo, sem data). Nao e falha, mas fica
               rastreavel: quem foi ignorado e por que
    alertas:   lista de (mensagem, severidade) - condicao do lote inteiro, nao
               de um item. severidade "atencao" (ex: origem vazia) ou "erro"
               (ex: trava de exclusao em massa que exige rerun manual). Puxa o
               status pra cima mesmo sem erro/ignorado por item
    """
    erros = erros or []
    ignorados = ignorados or []
    alertas = alertas or []
    agora = datetime.now(timezone.utc)
    #amarra o lote a rodada de ci. no cron um lote e uma rodada inteira; se o
    #gripho virar event-driven, um lote passa a ser uma mensagem - mesmo esquema
    lote_id = f"{integracao_id}_{agora.strftime('%Y%m%dT%H%M%S')}"
    #run_id da rastreabilidade (liga o lote a rodada do actions) e blinda o nome
    #do arquivo contra duas execucoes no mesmo segundo; local cai num aleatorio
    run_id = os.getenv("GITHUB_RUN_ID") or uuid.uuid4().hex[:8]
    lote_id = f"{lote_id}_{run_id}"

    total = {chave: sum(g.get(chave, 0) for g in grupos)
             for chave in ("origem", "criar", "editar", "nada", "excluir", "ignorados")}

    #ignorado e item que a origem nao tinha como entregar - nao e falha.
    #se virasse erro, o job ficaria vermelho pra sempre e ninguem olharia mais.
    #alerta e condicao do lote (origem vazia, trava de exclusao): puxa o status
    #pra cima mesmo sem erro/ignorado por item. o pior sempre vence
    tem_alerta_erro = any(sev == "erro" for _, sev in alertas)
    tem_alerta_atencao = any(sev == "atencao" for _, sev in alertas)
    if erros or tem_alerta_erro:
        status = "erro"
    elif total["ignorados"] or tem_alerta_atencao:
        status = "atencao"
    else:
        status = "ok"

    #agrupa por (mensagem, status_code): senao erro sistemico vira centenas de
    #linhas iguais, e o status http fica coluna propria no bi (401 != 500)
    poragrupamento = {}
    for erro in erros:
        chave, mensagem = erro[0], erro[1]
        poragrupamento.setdefault((mensagem, _statusCode(erro)), []).append(str(chave))

    #mesmo desenho pros ignorados, agrupando por motivo
    porignorado = {}
    for chave, motivo in ignorados:
        porignorado.setdefault(motivo, []).append(str(chave))

    dados = {
        "lote_id": lote_id,
        "run_id": run_id,
        "integracao_id": integracao_id,
        "integracao_nome": integracao_nome,
        "origem": origem,
        "destino": destino,
        "timestamp": agora.isoformat(timespec="seconds"),
        "duracao_s": round((agora - inicio).total_seconds()) if inicio else None,
        "status": status,
        "processados": total["origem"],
        "criados": total["criar"],
        "atualizados": total["editar"],
        "apagados": total["excluir"],
        "inalterados": total["nada"],
        "ignorados": total["ignorados"],
        "grupos": [{
            "grupo": g.get("nome", ""),
            "processados": g.get("origem", 0),
            "criados": g.get("criar", 0),
            "atualizados": g.get("editar", 0),
            "apagados": g.get("excluir", 0),
            "inalterados": g.get("nada", 0),
            "ignorados": g.get("ignorados", 0),
        } for g in grupos],
        "erros": [{
            "mensagem": mensagem,
            "status_code": status_code,
            "itens_afetados": len(chaves),
            "amostra": chaves[:AMOSTRA_ERRO],
        } for (mensagem, status_code), chaves in poragrupamento.items()],
        #detalhe dos ignorados: alimenta a amostra na tabela de execucoes e, no
        #futuro, uma tabela propria de ocorrencias sem precisar mudar o contrato
        "ignorados_detalhe": [{
            "motivo": motivo,
            "itens_afetados": len(chaves),
            "amostra": chaves[:AMOSTRA_ERRO],
        } for motivo, chaves in porignorado.items()],
        #condicoes do lote (origem vazia, trava de exclusao) - viram a coluna
        #alertas na tabela de execucoes e ja definem o status acima
        "alertas": [{"mensagem": mensagem, "severidade": severidade}
                    for mensagem, severidade in alertas],
        #detalhe por item (1 linha por item afetado, erro ou ignorado): alimenta
        #a tabela ocorrencias, pro drill sem teto de amostra e sem parsear string
        "ocorrencias": (
            [{"item": str(e[0]), "categoria": "erro", "motivo": e[1],
              "status_code": _statusCode(e)} for e in erros]
            + [{"item": str(chave), "categoria": "ignorado", "motivo": motivo,
                "status_code": None} for chave, motivo in ignorados]
        ),
    }

    os.makedirs(PASTA, exist_ok=True)
    caminho = os.path.join(PASTA, f"{lote_id}.json")
    with open(caminho, "w", encoding="utf-8") as arquivo:
        json.dump(dados, arquivo, ensure_ascii=False, indent=2)
    print(f"resumo: {caminho} ({status})")
    return caminho
