import csv
import io
import requests
from bs4 import BeautifulSoup

BASE_URL = "https://forms.maplebear.com.br/portal_qa/resultado/{}/"

headers = {
    "User-Agent": "Mozilla/5.0"
}

rows = []

# Cabeçalho
rows.append([
    "escola_id",
    "escola",
    "D1",
    "D2",
    "D3",
    "D4",
])

for escola_id in range(1, 1001):

    url = BASE_URL.format(escola_id)

    try:
        response = requests.get(
            url,
            headers=headers,
            timeout=15
        )

        if response.status_code != 200:
            continue

        soup = BeautifulSoup(
            response.text,
            "html.parser"
        )

        # Nome da escola:
        # <div class="school-details">
        #     <h3>Nome da Escola</h3>
        # </div>
        escola_element = soup.select_one(
            ".school-details h3"
        )

        escola = (
            escola_element.get_text(strip=True)
            if escola_element
            else ""
        )

        # Notas dos 4 domínios
        scores = soup.select(
            ".domain-score-value"
        )

        values = [
            score.get_text(strip=True)
            for score in scores
        ]

        # Garantir exatamente 4 colunas
        values = values[:4]

        while len(values) < 4:
            values.append("")

        rows.append([
            escola_id,
            escola,
            values[0],
            values[1],
            values[2],
            values[3],
        ])

    except requests.RequestException:
        continue


# Gera o CSV em memória
output = io.StringIO()

writer = csv.writer(output)
writer.writerows(rows)

# Exibe somente o CSV no log
print(output.getvalue())