"""
Resumo de execucao no formato que alimenta o dashboard.

Contrato unico pra qualquer integracao: se todo pipeline gravar com o mesmo
desenho, o dashboard nao precisa saber nada sobre nenhum deles.

Grava um json por execucao (nao sobrescreve) porque o dashboard precisa de
historico - sem isso nao da pra ver tendencia nem detectar "parou de rodar".
A conversao pra parquet fica no metricas.py, pra pandas e pyarrow nao entrarem
no requirements de todo pipeline.
"""

import json
import os
from datetime import datetime, timezone

PASTA = "resumos"
#quantos ids guardar por tipo de erro - o suficiente pra investigar, sem inchar
AMOSTRA_ERRO = 10


def gravar(integracao_id, integracao_nome, origem, destino, grupos,
           erros=None, inicio=None):
    """
    grupos: lista de dicts, um por tipo de conteudo, cada um com
            nome, origem, criar, editar, nada, excluir, ignorados
    erros:  lista de (chave, mensagem) - o formato que os pipelines ja usam
    """
    erros = erros or []
    agora = datetime.now(timezone.utc)
    #identifica o lote. no cron um lote e uma rodada inteira; se o gripho virar
    #event-driven, um lote passa a ser uma mensagem - mesmo esquema, outra escala
    lote_id = f"{integracao_id}_{agora.strftime('%Y%m%dT%H%M%S')}"

    total = {chave: sum(g.get(chave, 0) for g in grupos)
             for chave in ("origem", "criar", "editar", "nada", "excluir", "ignorados")}

    #ignorado e item que a origem nao tinha como entregar - nao e falha.
    #se virasse erro, o job ficaria vermelho pra sempre e ninguem olharia mais
    if erros:
        status = "erro"
    elif total["ignorados"]:
        status = "atencao"
    else:
        status = "ok"

    #agrupa por mensagem, senao erro sistemico vira centenas de linhas iguais
    poragrupamento = {}
    for chave, mensagem in erros:
        poragrupamento.setdefault(mensagem, []).append(str(chave))

    dados = {
        "lote_id": lote_id,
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
            "itens_afetados": len(chaves),
            "amostra": chaves[:AMOSTRA_ERRO],
        } for mensagem, chaves in poragrupamento.items()],
    }

    os.makedirs(PASTA, exist_ok=True)
    caminho = os.path.join(PASTA, f"{lote_id}.json")
    with open(caminho, "w", encoding="utf-8") as arquivo:
        json.dump(dados, arquivo, ensure_ascii=False, indent=2)
    print(f"resumo: {caminho} ({status})")
    return caminho
