import tools.aem as aem
import tools.chatvolt as chatvolt
import tools.extracao as extracao
from dotenv import load_dotenv
from dateutil import parser
from datetime import timezone
from collections import defaultdict
import sys
import os

load_dotenv()
token = os.getenv("CHATVOLT_TOKEN") or chatvolt.TOKEN
datastore = os.getenv("DATASTORE_ID") or chatvolt.DATASTORE_ID

#marca a procedencia dos datasources que esse pipeline gerencia
SISTEMA = "aem"

#tipo -> pasta da url publica do portal
PASTA_PUBLICA = {
    "evento": "events",
    "newsletter": "posts/posts-newsletter",
    "post": "posts",
}

#limites pra nao apagar em massa por engano
LIMITE_ORFAOS_PCT = 10
LIMITE_ORFAOS_MIN = 5
#so libera exclusao em massa se rodar manualmente confirmando
CONFIRMA_EXCLUSAO = os.getenv("CONFIRMA_EXCLUSAO_EM_MASSA", "").lower() == "true"
#quantos ids mostrar por tipo de erro no resumo final
AMOSTRA_ERRO = 10
#de quantos em quantos itens imprimir o progresso
PASSO_LOG = 25


class ConteudoIndisponivel(Exception):
    """404 no aem ou no portal: o item existe na listagem mas o conteudo nao."""


#o aem manda data sem fuso e o chatvolt manda iso com fuso, comparar os dois
#direto levanta TypeError. to assumindo que o aem grava em utc, confirmar com o dev
def paraUtc(valor):
    if not valor:
        return None
    data = parser.parse(valor)
    if data.tzinfo is None:
        return data
    return data.astimezone(timezone.utc).replace(tzinfo=None)


def diferenca(itensaem, filtro, tipo, destino, itenscomerro):
    criar = editar = nada = semdata = naorigem = sempagina = 0

    #cada item custa 2 ou 3 chamadas ao aem, entao o laco fica minutos mudo
    total = sum(1 for i in itensaem if filtro(i["path"]))
    print(f"{tipo}: {total} item(ns) na origem", flush=True)

    for item in itensaem:
        caminho = item["path"]
        if not filtro(caminho):
            continue
        naorigem += 1
        if naorigem % PASSO_LOG == 0:
            print(f"  {tipo} {naorigem}/{total}...", flush=True)

        chave = caminho
        origem = paraUtc(item.get("lastModified"))

        #sem data nao da pra saber se mudou. se eu chutar uma data antiga ele
        #recria toda execucao, entao prefiro contar e pular
        if origem is None:
            semdata += 1
            destino.pop(chave, None)
            continue

        if chave not in destino:
            try:
                criarArtigo(datastore, token, item, tipo)
                criar += 1
            except ConteudoIndisponivel:
                #nunca chegou no chatvolt, entao nao ha o que apagar. so conta
                sempagina += 1
            except Exception as e:
                itenscomerro.append((chave, str(e)))
            continue

        if paraUtc(destino[chave]["updatedAt"]) < origem:
            registro = destino.pop(chave)
            #tira da lista antes de tentar, senao um erro no envio vira orfao
            try:
                #o chatvolt nao substitui o texto num update, entao cria e apaga.
                #nessa ordem: se o create falhar, o conteudo antigo continua no ar
                criarArtigo(datastore, token, item, tipo)
                chatvolt.deletarDatasource(token, registro["id"])
                editar += 1
            except ConteudoIndisponivel:
                #despublicaram no portal: devolve pra lista pra virar orfao e
                #sair do indice. a trava de exclusao em massa cobre o caso de
                #o portal inteiro cair
                destino[chave] = registro
                sempagina += 1
            except Exception as e:
                itenscomerro.append((chave, str(e)))
        else:
            nada += 1
            #risca da lista, o que sobrar no fim e orfao
            destino.pop(chave)

    return {"criar": criar, "editar": editar, "nada": nada, "semdata": semdata,
            "naorigem": naorigem, "sempagina": sempagina}


def varrerOrfaos(tipo, orfaos, naorigem, totaldestino, itenscomerro):
    """
    Apaga o que sobrou no destino daquele tipo. Devolve (excluidos, abortou).
    """
    if not orfaos:
        return 0, False

    #se o aem nao devolveu nada desse tipo provavelmente a consulta falhou,
    #entao todo o destino viraria orfao de uma vez
    if not naorigem:
        print(f"{tipo}: origem vazia - abortando sem deletar nada")
        return 0, True

    pctdestino = (len(orfaos) / totaldestino * 100) if totaldestino else 0
    pctorigem = len(orfaos) / naorigem * 100
    exclusaoemmassa = (len(orfaos) >= LIMITE_ORFAOS_MIN
                       and (pctdestino > LIMITE_ORFAOS_PCT or pctorigem > LIMITE_ORFAOS_PCT))

    if exclusaoemmassa and not CONFIRMA_EXCLUSAO:
        print(f"{tipo}: orfaos demais - {len(orfaos)} item(ns) = {pctdestino:.0f}% do destino "
              f"({totaldestino}) e {pctorigem:.0f}% da origem ({naorigem}) - abortando sem deletar")
        print("se a exclusao for real, rodar o workflow manualmente com CONFIRMA_EXCLUSAO_EM_MASSA=true")
        for chave, dados in orfaos.items():
            print(f"  {chave} -> {dados['id']}")
        return 0, True

    if exclusaoemmassa:
        print(f"{tipo}: exclusao em massa confirmada manualmente - {len(orfaos)} item(ns)")

    excluidos = 0
    for chave, dados in orfaos.items():
        try:
            chatvolt.deletarDatasource(token, dados["id"])
            excluidos += 1
        except Exception as e:
            itenscomerro.append((chave, str(e)))
    return excluidos, False


def reportarErros(itenscomerro):
    if not itenscomerro:
        return
    #agrupa por mensagem, senao erro sistemico enche o log com centenas de linhas iguais
    porerro = defaultdict(list)
    for chave, erro in itenscomerro:
        porerro[erro].append(chave)

    print(f"\n{len(itenscomerro)} falha(s) em {len(porerro)} tipo(s):")
    for erro, chaves in porerro.items():
        print(f"  {len(chaves)}x {erro}")
        print(f"     {', '.join(chaves[:AMOSTRA_ERRO])}" + (" ..." if len(chaves) > AMOSTRA_ERRO else ""))


def montarTextoEvento(propriedades):
    #evento nao tem pagina publicada, o conteudo sao os campos do fragmento.
    #so gravo fato: "ja aconteceu" envelheceria aqui dentro, porque o
    #lastModified do aem nao muda quando a data do evento passa
    partes = []
    descricao = propriedades.get("description")
    if descricao:
        partes.append(extracao.extrair_texto_html(descricao))

    for rotulo, campo in (("Data inicial", "initialDate"), ("Data final", "finishDate")):
        valor = propriedades.get(campo)
        if valor:
            partes.append(f"{rotulo}: {parser.parse(valor).strftime('%d/%m/%Y %H:%M')}")

    if str(propriedades.get("allDay", "")).lower() == "true":
        partes.append("Evento o dia todo.")

    #o pipeline antigo so usa o local como fallback do link, entao o lugar do
    #evento nunca chega no indice
    local = propriedades.get("local")
    if local:
        partes.append(f"Local: {local}")

    link = propriedades.get("buttonLink")
    if link:
        partes.append(f"Link para acessar o evento: {link}")

    return " ".join(partes)


def criarArtigo(datastore, token, item, tipo):
    caminho = item["path"]
    #os 51 posts que dao 404 no portal tambem nao tem fragmento no author,
    #entao a indisponibilidade pode aparecer aqui ou na busca da pagina
    propriedades = aem.obterPropriedades(caminho)
    if propriedades is None:
        raise ConteudoIndisponivel(f"sem fragmento no aem: {caminho}")

    titulo = propriedades.get("title") or item.get("title") or ""
    if not titulo:
        raise ValueError("item sem titulo")

    if tipo == "evento":
        texto = montarTextoEvento(propriedades)
    else:
        #25% das publicacoes marcadas como ativas dao 404 no portal.
        #404 e conteudo despublicado, timeout ou 500 e outra coisa - por isso
        #uso o obterPaginaPublicada, que separa os dois casos
        pagina = aem.obterPaginaPublicada(caminho)
        if pagina is None:
            raise ConteudoIndisponivel(f"pagina fora do ar: {caminho}")
        texto = extracao.extrair_texto_json(pagina)

    #tem post que e so banner e titulo, sem corpo. vai continuar assim, entao
    #tratar como erro deixaria o job vermelho pra sempre
    if not texto:
        raise ConteudoIndisponivel(f"pagina sem texto: {caminho}")

    #a area vem como tag do aem (maple-bear:area/academico), o getMarkArea traduz
    area = (chatvolt.getMarkArea(propriedades) or "").strip("[] ").replace("Área ", "")
    tags = [t for t in (tipo, area) if t and len(t) <= 25]

    #o name do datasource nao e indexado, por isso titulo e area vao no texto
    prefixo = f"Tipo: {tipo} "
    if area:
        prefixo += f"Área: {area} "
    prefixo += f"Título: {titulo} "

    return chatvolt.criarDatasource(
        datastoreid=datastore,
        token=token,
        nome=titulo,
        texto=prefixo + texto,
        sistemaexterno=SISTEMA,
        idsistemaexterno=caminho,
        sourceUrl=aem.getPathByName(item["name"], PASTA_PUBLICA[tipo]),
        tags=tags,
        tipo=tipo,
    )


def main():
    #newsletter e evento moram os dois no dam, vem na mesma consulta
    consultaDam = {
        "type": "dam:Asset",
        "property": "jcr:content/cq:lastReplicationAction",
        "property.value": "Activate",
        "p.limit": "-1",
        "orderby": "path"
    }
    #publicacao e cq:Page, fora do dam
    consultaPosts = {
        "path": "/content/maple-bear/posts",
        "type": "cq:Page",
        "property": "jcr:content/cq:lastReplicationAction",
        "property.value": "Activate",
        "p.limit": "-1",
        "orderby": "path"
    }

    #separado por tipo pra uma consulta do aem falhando nao transformar
    #os itens dos outros tipos em orfaos
    destino = {"evento": {}, "newsletter": {}, "post": {}}

    for ds in chatvolt.obterTodosDatasources(datastore, token):
        config = ds.get("config") or {}
        #igualdade exata: com startswith um prefixo vizinho entraria por engano
        if config.get("sistemaexterno") != SISTEMA:
            continue
        tipo = config.get("tipo")
        if tipo in destino:
            destino[tipo][config.get("idsistemaexterno")] = {"id": ds["id"], "updatedAt": ds["updatedAt"]}

    #guarda o tamanho antes porque os dicionarios esvaziam no diff
    totaldestino = {t: len(d) for t, d in destino.items()}

    damaem = aem.getAllContentFragment(consultaDam)
    postsaem = aem.getAllContentFragment(consultaPosts)

    itenscomerro = []
    resultado = {
        "evento": diferenca(damaem, aem.isEvent, "evento", destino["evento"], itenscomerro),
        "newsletter": diferenca(damaem, aem.isNewsletter, "newsletter", destino["newsletter"], itenscomerro),
        "post": diferenca(postsaem, aem.isPost, "post", destino["post"], itenscomerro),
    }

    abortou = False
    excluidos = {t: 0 for t in destino}
    for tipo in destino:
        excluidos[tipo], parou = varrerOrfaos(
            tipo, destino[tipo], resultado[tipo]["naorigem"], totaldestino[tipo], itenscomerro)
        abortou = abortou or parou

    print(f"{'tipo':<12} {'origem':>7} {'destino':>8} {'criar':>7} {'editar':>7} "
          f"{'nada':>6} {'excluir':>8} {'s/conteudo':>11} {'s/data':>7}")
    for tipo, r in resultado.items():
        print(f"{tipo:<12} {r['naorigem']:>7} {totaldestino[tipo]:>8} {r['criar']:>7} "
              f"{r['editar']:>7} {r['nada']:>6} {excluidos[tipo]:>8} "
              f"{r['sempagina']:>11} {r['semdata']:>7}")

    #um item com erro nao pode impedir os outros de rodar, entao so encerra aqui
    reportarErros(itenscomerro)
    if itenscomerro or abortou:
        sys.exit(1)


if __name__ == '__main__':
    main()
