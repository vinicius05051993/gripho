import tools.chatvolt as chatvolt
from dotenv import load_dotenv
import os
import tools.kb as kb
import tools.extracao as extracao
from dateutil import parser
from datetime import datetime, timezone
from collections import defaultdict
import sys
import tools.resumo as resumo
load_dotenv()
token = os.getenv("CHATVOLT_TOKEN") or chatvolt.TOKEN
datastore = os.getenv("DATASTORE_ID") or chatvolt.DATASTORE_ID


#marca a procedencia dos datasources que esse pipeline gerencia
SISTEMA = "baseconhecimento"
#limites pra nao apagar em massa por engano
LIMITE_ORFAOS_PCT = 10
LIMITE_ORFAOS_MIN = 5
#so libera exclusao em massa se rodar manualmente confirmando
CONFIRMA_EXCLUSAO = os.getenv("CONFIRMA_EXCLUSAO_EM_MASSA", "").lower() == "true"
#quantos ids mostrar por tipo de erro no resumo final
AMOSTRA_ERRO = 10


class ConteudoIndisponivel(Exception):
    """O artigo existe no hub mas nao tem corpo pra indexar."""


def statusCode(e):
    #o status http so existe quando a falha veio de uma resposta (401, 500...);
    #timeout e erro de conexao nao tem response, e ai fica None
    resposta = getattr(e, "response", None)
    return getattr(resposta, "status_code", None)


def sincronizar (contadores,itensComErro,alertas):
    itensexistentes={}
    datasource = chatvolt.obterTodosDatasources(datastore,token)
    dadoskb = kb.getPosts()
    contadores["editar"] = 0
    contadores["criar"] = 0
    contadores["nada"] = 0
    contadores["orfaos"] = 0
    contadores["ignorados"] = 0
    contadores["excluir"] = 0
   
    for ds in datasource:
        config = ds.get("config") or {}
        #igualdade exata: com startswith um prefixo vizinho entraria por engano
        if config.get("sistemaexterno") == SISTEMA:
            itensexistentes[config.get("idsistemaexterno")]={"id":ds["id"],"updatedAt":ds["updatedAt"]}
    #guarda o tamanho antes porque a variavel esvazia no loop abaixo
    totaldestino = len(itensexistentes)
    contadores["totaldestino"]=totaldestino
    contadores["origem"]=len(dadoskb)
    print(f"destino: {totaldestino} | origem: {len(dadoskb)}")
    for i, dk in enumerate(dadoskb, start=1):
        # pra dexar o log sem travar
        if i % 25 == 0:
            print(f"processando {i}/{len(dadoskb)}...")
        chave = str(dk["id"])
        if chave in itensexistentes:
            atualizado = parser.isoparse(dk["data_modificacao"])
            #esse if valida se o item ja existe e a data de modificação é diferente
            if parser.isoparse(itensexistentes[chave]["updatedAt"]) < atualizado:
                idantigo = itensexistentes[chave]["id"]
                #tira da lista antes de tentar, senao se der erro no envio o item vira orfao e some
                itensexistentes.pop(chave)
                try:
                    criarArtigo(datastore, token, dk)
                    chatvolt.deletarDatasource(token, idantigo)
                    contadores["editar"] += 1
                except ConteudoIndisponivel:
                    #esvaziaram o artigo no hub: devolve pra lista pra virar
                    #orfao e sair do indice, protegido pelas travas
                    itensexistentes[chave] = {"id": idantigo,
                                              "updatedAt": itensexistentes.get(chave, {}).get("updatedAt")}
                    contadores["ignorados"] += 1
                except Exception as e:
                    itensComErro.append((chave, str(e), statusCode(e)))
            #esse else valida que o item existe e não tem mudanças
            else:
                contadores["nada"]+=1
                itensexistentes.pop(chave)
        #esse if é pra criar um registro que não exista
        else:
            try:
                criarArtigo(datastore, token, dk)
                contadores["criar"] += 1
            except ConteudoIndisponivel:
                #nunca chegou no chatvolt, entao nao ha o que apagar. so conta
                contadores["ignorados"] += 1
            except Exception as e:
                itensComErro.append((chave, str(e), statusCode(e)))

    orfaos = len(itensexistentes)
    contadores["orfaos"]=len(itensexistentes)
    print(
    f"criar: {contadores['criar']} | "
    f"editar: {contadores['editar']} | "
    f"nada: {contadores['nada']} | "
    f"órfãos: {contadores['orfaos']}"
)

    #se o hub voltou vazio provavelmente é a api fora do ar, entao não apaga nada
    if not dadoskb:
        print("origem vazia - abortando sem deletar nada")
        #condicao do lote, nao erro: vira atencao no dashboard (nao sincronizou,
        #mas nao quebrou nada; costuma ser transitorio)
        alertas.append(("origem vazia - API do hub possivelmente fora do ar", "atencao"))
        reportarErros(itensComErro)
        sys.exit(1)

    #muito orfão de uma vez normalmente é bug, entao para e avisa
    pctdestino = (orfaos / totaldestino * 100) if totaldestino else 0
    pctorigem = (orfaos / len(dadoskb) * 100) if dadoskb else 0
    exclusaoemmassa = orfaos >= LIMITE_ORFAOS_MIN and (pctdestino > LIMITE_ORFAOS_PCT or pctorigem > LIMITE_ORFAOS_PCT)
    if exclusaoemmassa and not CONFIRMA_EXCLUSAO:
        print(
            f"órfãos demais: {orfaos} item(ns) = {pctdestino:.0f}% do destino ({totaldestino}) "
            f"e {pctorigem:.0f}% da origem ({len(dadoskb)}) - abortando sem deletar nada"
        )
        print("se a exclusão for real, rodar o workflow manualmente com CONFIRMA_EXCLUSAO_EM_MASSA=true")
        for chave, dados in itensexistentes.items():
            print(f"  {chave} -> {dados['id']}")
        #trava de seguranca: bloqueou e exige acao manual -> erro (vermelho),
        #senao ficaria travado em silencio e os orfaos nunca seriam limpos
        alertas.append((
            f"exclusao em massa bloqueada: {orfaos} orfaos = {pctdestino:.0f}% do destino "
            f"e {pctorigem:.0f}% da origem - rerun manual com CONFIRMA_EXCLUSAO_EM_MASSA=true",
            "erro"))
        reportarErros(itensComErro)
        sys.exit(1)
    if exclusaoemmassa:
        print(f"exclusão em massa confirmada manualmente: {orfaos} item(ns)")

    for chave, dados in itensexistentes.items():
            try:
                chatvolt.deletarDatasource(token, dados["id"])
                contadores["excluir"] += 1
            except Exception as e:
                itensComErro.append((chave, str(e), statusCode(e)))

    print(f"excluir: {contadores['excluir']}")

    #só encerra aqui pra um item com erro não impedir os outros de rodar
    if itensComErro:
        reportarErros(itensComErro)
        sys.exit(1)

def main():
    contadores = {}
    itensComErro = []
    alertas = []
    inicio = datetime.now(timezone.utc)
    try:
        sincronizar(contadores, itensComErro, alertas)
    except Exception as e:
        #registra pra falha inesperada aparecer no resumo, e relanca pra o
        #processo sair com codigo != 0 e o job ficar vermelho no actions
        itensComErro.append(("execucao", str(e), statusCode(e)))
        raise
    finally:
        #o finally roda ate com sys.exit, entao toda execucao gera resumo
        resumo.gravar(
            integracao_id="kb_chatvolt",
            integracao_nome="Hub de Conhecimento para ChatVolt",
            origem="Base de Conhecimento",
            destino="ChatVolt",
            grupos=[{
                "nome": "artigo",
                "origem": contadores.get("origem", 0),
                "criar": contadores.get("criar", 0),
                "editar": contadores.get("editar", 0),
                "nada": contadores.get("nada", 0),
                "excluir": contadores.get("excluir", 0),
                "ignorados": contadores.get("ignorados", 0),
            }],
            erros=itensComErro,
            alertas=alertas,
            inicio=inicio,
        )


def reportarErros(itensComErro):
    #chamar antes de qualquer sys.exit, senao as falhas somem do log
    if not itensComErro:
        return
    #agrupa por mensagem, senao erro sistemico enche o log com 300 linhas iguais
    porerro = defaultdict(list)
    for item in itensComErro:
        #aceita (chave, mensagem) ou (chave, mensagem, status_code)
        chave, erro = item[0], item[1]
        porerro[erro].append(chave)

    print(f"\n{len(itensComErro)} falha(s) em {len(porerro)} tipo(s):")
    for erro, chaves in porerro.items():
        print(f"  {len(chaves)}x {erro}")
        print(f"     {', '.join(chaves[:AMOSTRA_ERRO])}" + (" ..." if len(chaves) > AMOSTRA_ERRO else ""))

def criarArtigo(datastore,token,artigo):
    dadoscriar = kb.getPostDetails(artigo)
    titulo = dadoscriar.get("metadata", {}).get("title", "")
    html = dadoscriar.get("content", {}).get("html", "")
    dadosextraido = extracao.extrair_texto_html(html)
    idsistemaexterno = str(dadoscriar.get("metadata", {}).get("id"))
    metadata = dadoscriar.get("metadata") or {}
    categoria = (metadata.get("category") or {}).get("name", "")
    subcategoria = (metadata.get("subcategory") or {}).get("name", "")
    tags = metadata.get("tags") or []
    tagsfiltradas = [t for t in tags if t and len(t) <= 25]
    tagstexto     = [t for t in tags if t and len(t) > 25]
    prefixo = f"Categoria: {categoria} Subcategoria: {subcategoria} "
    if tagstexto:
        prefixo += f"Tags: {', '.join(tagstexto)} "
    prefixo += f"Título: {titulo} "
    #medido em 295 artigos: hoje nenhum vem vazio. mas sem essa checagem, um
    #artigo salvo em branco viraria um datasource so com o prefixo - lixo no
    #indice, sem ninguem ficar sabendo
    if not dadosextraido.strip():
        raise ConteudoIndisponivel(f"artigo sem corpo: {idsistemaexterno}")
    dadosextraido = prefixo + dadosextraido
    return chatvolt.criarDatasource(
        datastoreid=datastore,
        token=token,
        nome=titulo,
        texto=dadosextraido,
        sistemaexterno=SISTEMA,
        idsistemaexterno=idsistemaexterno,
        sourceUrl=artigo["url_detalhes"],
        tags=tagsfiltradas,
    )




if __name__ == '__main__':
    main()