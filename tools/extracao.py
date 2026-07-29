from bs4 import BeautifulSoup
import re

def extrair_texto_html(html):
    texto = BeautifulSoup(html,"html.parser").get_text(separator=" ")
    texto = re.sub(r'[\u200c\u2000-\u200f\u2028-\u202f\u205f-\u206f]','',texto)
    texto = re.sub(r'\u00a0', ' ',texto)
    #texto = re.sub(r'\u200b', ' ',texto)
    texto = ' '.join(texto.split())
    return texto
