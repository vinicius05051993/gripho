"""
Le os resumos gravados pelos pipelines e escreve quatro tabelas em parquet,
prontas pro Databricks (execucoes/grupos/erros resumidas + ocorrencias, o
detalhe por item).

    python metricas.py

Fica separado dos pipelines de proposito: pandas e pyarrow sao pesados, e uma
falha no envio de metrica nao pode derrubar a sincronizacao. Quando o gripho
migrar pro azure, so este arquivo muda.

Layout de saida, particionado por data (convencao do hive - o databricks le a
pasta inteira como uma tabela e consegue pular particoes na consulta):

    metricas/execucoes/  ano=2026/mes=08/dia=02/<lote_id>.parquet
    metricas/grupos/     ano=2026/mes=08/dia=02/<lote_id>.parquet
    metricas/erros/      ano=2026/mes=08/dia=02/<lote_id>.parquet
    metricas/ocorrencias/ano=2026/mes=08/dia=02/<lote_id>.parquet

Um arquivo por execucao porque parquet e imutavel: nao da pra acrescentar linha
num arquivo existente sem reescrever tudo.
"""

import json
import glob
import os
import pandas as pd

try:
    #so ajuda no local: carrega .env (gitignored) pra rodar sem exportar var na mao.
    #em producao (actions) as vars vem do ambiente e o dotenv nem precisa existir
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

PASTA_RESUMOS = "resumos"
PASTA_SAIDA = "metricas"

COLUNAS_EXECUCAO = [
    "lote_id", "run_id", "integracao_id", "integracao_nome", "origem", "destino",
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
    df = pd.DataFrame(linhas)
    #status_code e inteiro que pode faltar (timeout/erro de conexao nao tem):
    #Int64 preserva o inteiro com nulo, senao o pandas joga a coluna toda pra
    #float e o status chega no bi como 401.0
    if "status_code" in df.columns:
        df["status_code"] = df["status_code"].astype("Int64")
    df.to_parquet(caminho, index=False)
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
    #o azure aceita connection string com AccountKey ou no formato SAS
    #(BlobEndpoint=...;SharedAccessSignature=...). quando vem so a url da conta
    #seguida do SAS ("https://conta.blob.../;SharedAccessSignature=...") falta a
    #chave BlobEndpoint= pro parser, entao adiciona
    if conexao.strip().lower().startswith("http"):
        conexao = "BlobEndpoint=" + conexao.strip()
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

    #amostra dos ignorados por motivo, achatada numa string (o power bi nao lida
    #bem com lista) - e assim "qual item foi ignorado" chega no bi sem precisar
    #de uma tabela nova, mantendo as tres de hoje
    ignorados_amostra = "; ".join(
        f"{d['motivo']}: {', '.join(d['amostra'])}"
        for d in resumo.get("ignorados_detalhe", []) if d.get("amostra")
    )
    #condicoes do lote (origem vazia, trava de exclusao): o status ja pinta a
    #celula, aqui vai o porque pro drill
    alertas = "; ".join(
        f"{a['severidade']}: {a['mensagem']}" for a in resumo.get("alertas", [])
    )
    execucao_row = {coluna: resumo.get(coluna) for coluna in COLUNAS_EXECUCAO}
    execucao_row["ignorados_amostra"] = ignorados_amostra
    execucao_row["alertas"] = alertas
    execucao = [execucao_row]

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
              #status http da falha (401 token expirado, 500...); None quando a
              #falha nao veio de resposta http (timeout, erro de conexao)
              "status_code": e.get("status_code"),
              "itens_afetados": e["itens_afetados"],
              #o power bi nao lida bem com lista, entao junta numa string so
              "amostra": ", ".join(e["amostra"])}
             for e in resumo.get("erros", [])]

    #detalhe por item: 1 linha por item afetado (erro ou ignorado). e o drill das
    #tabelas resumo - sem teto de amostra e sem parsear string
    ocorrencias = [{"lote_id": lote_id,
                    "item": o["item"],
                    "categoria": o["categoria"],
                    "motivo": o["motivo"],
                    "status_code": o.get("status_code")}
                   for o in resumo.get("ocorrencias", [])]

    gerados = [
        gravarTabela("execucoes", execucao, timestamp, lote_id),
        gravarTabela("grupos", grupos, timestamp, lote_id),
        gravarTabela("erros", erros, timestamp, lote_id),
        gravarTabela("ocorrencias", ocorrencias, timestamp, lote_id),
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
