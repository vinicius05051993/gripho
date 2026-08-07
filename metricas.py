"""
Le os resumos gravados pelos pipelines e escreve tres tabelas em parquet,
prontas pro Databricks.

    python metricas.py

Fica separado dos pipelines de proposito: pandas e pyarrow sao pesados, e uma
falha no envio de metrica nao pode derrubar a sincronizacao. Quando o gripho
migrar pro azure, so este arquivo muda.

Layout de saida, particionado por data (convencao do hive - o databricks le a
pasta inteira como uma tabela e consegue pular particoes na consulta):

    metricas/execucoes/ano=2026/mes=08/dia=02/<lote_id>.parquet
    metricas/grupos/   ano=2026/mes=08/dia=02/<lote_id>.parquet
    metricas/erros/    ano=2026/mes=08/dia=02/<lote_id>.parquet

Um arquivo por execucao porque parquet e imutavel: nao da pra acrescentar linha
num arquivo existente sem reescrever tudo.
"""

import json
import glob
import os
import pandas as pd

PASTA_RESUMOS = "resumos"
PASTA_SAIDA = "metricas"

COLUNAS_EXECUCAO = [
    "lote_id", "integracao_id", "integracao_nome", "origem", "destino",
    "timestamp", "duracao_s", "status", "processados", "criados",
    "atualizados", "apagados", "inalterados", "ignorados",
]


def caminhoParticionado(tabela, timestamp, lote_id):
    data = pd.Timestamp(timestamp)
    pasta = os.path.join(PASTA_SAIDA, tabela,
                         f"ano={data.year}", f"mes={data.month:02d}", f"dia={data.day:02d}")
    os.makedirs(pasta, exist_ok=True)
    return os.path.join(pasta, f"{lote_id}.parquet")


def gravarTabela(tabela, linhas, timestamp, lote_id):
    #execucao sem erro nao gera linha na tabela de erros, e isso e normal
    if not linhas:
        return None
    caminho = caminhoParticionado(tabela, timestamp, lote_id)
    pd.DataFrame(linhas).to_parquet(caminho, index=False)
    return caminho


def enviarBlob(caminhos):
    """
    Sobe os parquet pro Azure Blob. Mesma convencao do modulo do magento:
    uma pasta por tabela dentro do container.

    Nao levanta excecao: metrica que nao chega e ruim, mas nao pode derrubar
    o job de sincronizacao, que ja rodou e deu certo.
    """
    conexao = os.getenv("AZURE_BLOB_CONNECTION_STRING")
    if not conexao:
        print("AZURE_BLOB_CONNECTION_STRING nao definida - parquet so local")
        return 0

    try:
        from azure.storage.blob import BlobServiceClient
    except ImportError:
        print("azure-storage-blob nao instalado - parquet so local")
        return 0

    container = os.getenv("AZURE_BLOB_CONTAINER", "landing-gripho")
    enviados = 0
    try:
        cliente = BlobServiceClient.from_connection_string(conexao)
        for caminho in caminhos:
            #o caminho relativo dentro de metricas/ ja e a estrutura de pastas
            destino = os.path.relpath(caminho, PASTA_SAIDA).replace(os.sep, "/")
            with open(caminho, "rb") as arquivo:
                cliente.get_blob_client(container, destino).upload_blob(arquivo, overwrite=True)
            enviados += 1
    except Exception as e:
        print(f"falha ao enviar pro blob: {e}")
    return enviados


def converter(resumo):
    lote_id = resumo["lote_id"]
    timestamp = resumo["timestamp"]

    execucao = [{coluna: resumo.get(coluna) for coluna in COLUNAS_EXECUCAO}]

    #grupo so vale a pena quando ha mais de um: com um tipo so (o hub tem so
    #artigo) a linha seria copia da execucao. mesmo criterio da tabela de erros,
    #que nao gera linha quando nao ha erro
    grupos = resumo.get("grupos", [])
    if len(grupos) < 2:
        grupos = []
    #o lote_id em toda tabela e o que liga as tres no power bi
    grupos = [dict(g, lote_id=lote_id) for g in grupos]
    erros = [{"lote_id": lote_id,
              "mensagem": e["mensagem"],
              "itens_afetados": e["itens_afetados"],
              #o power bi nao lida bem com lista, entao junta numa string so
              "amostra": ", ".join(e["amostra"])}
             for e in resumo.get("erros", [])]

    gerados = [
        gravarTabela("execucoes", execucao, timestamp, lote_id),
        gravarTabela("grupos", grupos, timestamp, lote_id),
        gravarTabela("erros", erros, timestamp, lote_id),
    ]
    return [c for c in gerados if c]


def main():
    arquivos = sorted(glob.glob(os.path.join(PASTA_RESUMOS, "*.json")))
    if not arquivos:
        print(f"nenhum resumo em {PASTA_RESUMOS}/")
        return

    todos = []
    for caminho in arquivos:
        with open(caminho, encoding="utf-8") as arquivo:
            resumo = json.load(arquivo)
        gerados = converter(resumo)
        todos.extend(gerados)
        print(f"{resumo['lote_id']:<40} {resumo['status']:<8} {len(gerados)} tabela(s)")

    print(f"\n{len(arquivos)} resumo(s) -> {len(todos)} arquivo(s) parquet em {PASTA_SAIDA}/")

    enviados = enviarBlob(todos)
    if enviados:
        print(f"{enviados} arquivo(s) enviado(s) pro blob")


if __name__ == '__main__':
    main()
