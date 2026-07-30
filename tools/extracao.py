from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
import warnings
import re

#alguns campos do aem vem com xml dentro e o parser html avisa. como aqui eu so
#quero o texto, tanto faz o dialeto - o aviso poluiria o log a cada item
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)


def extrair_texto_html(html):
    texto = BeautifulSoup(html,"html.parser").get_text(separator=" ")
    texto = re.sub(r'[\u200c\u2000-\u200f\u2028-\u202f\u205f-\u206f]','',texto)
    texto = re.sub(r'\u00a0', ' ',texto)
    #texto = re.sub(r'\u200b', ' ',texto)
    texto = ' '.join(texto.split())
    return texto


#componentes do model.json do aem que carregam conteudo de verdade.
#o resto da arvore e menu, rodape e grid, iguais em toda pagina - se entrarem
#viram centenas de chunks quase identicos disputando espaco com o conteudo.
#medido: a travessia generica traz +13% de texto, e quase tudo e esse boilerplate.
PREFIXOS_RICHTEXT = ('richtext',)


def extrair_texto_json(dados):
    """
    Recolhe o texto de um model.json do AEM.
    Estende o find_all_objects do tools/aem.py, que perde 'card' e 'embedHtml'
    (medido: 6,5% do texto, afetando 32% das paginas).
    """
    pedacos = []
    vistos = set()

    def guarda(valor):
        if not valor:
            return
        texto = extrair_texto_html(valor) if ('<' in valor and '>' in valor) else ' '.join(valor.split())
        #o model.json repete o mesmo componente em varios ramos da arvore
        if texto and texto not in vistos:
            vistos.add(texto)
            pedacos.append(texto)

    def anda(obj):
        if isinstance(obj, dict):
            for chave, valor in obj.items():
                #richtext vem com sufixo variavel: richtext_copy_1008266151
                if chave.startswith(PREFIXOS_RICHTEXT) and isinstance(valor, dict):
                    guarda(valor.get('text'))
                #card_slider guarda os textos numa LISTA sob a chave 'card'
                elif chave == 'card':
                    for cartao in (valor if isinstance(valor, list) else [valor]):
                        if isinstance(cartao, dict):
                            guarda(cartao.get('title'))
                            guarda(cartao.get('text'))
                elif chave == 'embedHtml' and isinstance(valor, str):
                    guarda(valor)

            for item in obj.get('accordionItems', []) or []:
                guarda(item.get('accordionTitle'))
                guarda(item.get('paragraph'))

            for item in obj.get('tabsItems', []) or []:
                guarda(item.get('tabsItemTitle'))
                guarda(item.get('tabsItemText'))

            for valor in obj.values():
                anda(valor)

        elif isinstance(obj, list):
            for item in obj:
                anda(item)

    anda(dados)
    return ' '.join(pedacos)
