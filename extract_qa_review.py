import csv
import io
import random
import time

from playwright.sync_api import (
    sync_playwright,
    TimeoutError as PlaywrightTimeoutError,
)


BASE_URL = "https://forms.maplebear.com.br/portal_qa/resultado/{}/"


ESCOLA_IDS = [
    111, 117, 76, 104, 120, 110, 856, 273, 89, 38,
    878, 618, 112, 882, 114, 115, 20, 122, 130, 131,
    83, 138, 133, 669, 123, 691, 132, 270, 778, 52,
    135, 136, 137, 22, 144, 140, 155, 149, 265, 673,
    142, 152, 113, 812, 156, 103, 101, 107, 108, 775,
    102, 736, 876, 883, 109, 126, 127, 129, 124, 125,
    69, 128, 134, 150, 151, 148, 725, 147, 153, 157,
    163, 160, 55, 161, 162, 141, 165, 745, 164, 19,
    205, 21, 23, 24, 17, 13, 10, 25, 14, 12,
    258, 255, 256, 257, 268, 261, 27, 272, 274, 276,
    28, 285, 286, 287, 289, 282, 284, 259, 271, 275,
    279, 269, 46, 293, 294, 290, 29, 291, 292, 298,
    299, 301, 300, 306, 308, 307, 33, 34, 343, 305,
    297, 32, 304, 31, 309, 295, 100, 37, 39, 406,
    41, 42, 47, 48, 49, 51, 54, 35, 40, 44,
    36, 53, 490, 43, 60, 615, 56, 59, 61, 648,
    654, 66, 663, 642, 6, 57, 651, 660, 119, 121,
    146, 67, 679, 682, 685, 688, 7, 694, 695, 70,
    672, 707, 701, 676, 698, 68, 145, 75, 267, 713,
    716, 719, 722, 731, 739, 71, 748, 74, 728, 751,
    73, 710, 742, 77, 772, 78, 781, 787, 790, 796,
    799, 80, 805, 784, 793, 763, 296, 757, 802, 79,
    769, 760, 86, 818, 833, 836, 839, 848, 85, 853,
    859, 808, 809, 82, 830, 842, 845, 657, 824, 860,
    861, 863, 865, 866, 873, 875, 877, 880, 88, 867,
    733, 864, 874, 868, 871, 862, 879, 91, 821, 93,
    815, 97, 92, 98, 9, 94, 90, 99, 645, 63,
    62, 621, 633, 639, 636, 65, 87, 869, 870,
]


rows = [
    [
        "escola_id",
        "escola",
        "url",
        "D1",
        "D2",
        "D3",
        "D4",
        "Média",
    ]
]


def extract_school(page, escola_id):
    url = BASE_URL.format(escola_id)

    response = page.goto(
        url,
        wait_until="domcontentloaded",
        timeout=30000,
    )

    if response is None:
        return None

    if response.status == 403:
        return "403"

    if response.status >= 400:
        return None

    try:
        page.locator(
            ".domain-score-value"
        ).first.wait_for(
            state="visible",
            timeout=15000,
        )
    except PlaywrightTimeoutError:
        return None

    # Nome da escola
    escola_element = page.locator(
        ".school-details h3"
    ).first

    escola = escola_element.inner_text().strip()

    # Notas dos domínios
    scores = page.locator(
        ".domain-score-value"
    )

    values = []

    for i in range(min(scores.count(), 4)):
        values.append(
            scores.nth(i).inner_text().strip()
        )

    # Garantir exatamente 4 domínios
    while len(values) < 4:
        values.append("")

    media = ""

    numeric_values = []

    for v in values:
        try:
            numeric_value = float(
                v.replace("%", "")
                .replace(",", ".")
                .strip()
            )

            numeric_values.append(numeric_value)

        except ValueError:
            pass

    if numeric_values:
        media = f"{sum(numeric_values) / len(numeric_values):.2f}%"

    return [
        escola,
        url,
        values[0],
        values[1],
        values[2],
        values[3],
        media,
    ]


with sync_playwright() as p:

    browser = p.chromium.launch(
        headless=True
    )

    context = browser.new_context(
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/151.0.0.0 Safari/537.36"
        )
    )

    page = context.new_page()

    total = len(ESCOLA_IDS)

    for index, escola_id in enumerate(
        ESCOLA_IDS,
        start=1
    ):

        print(
            f"Consultando escola {escola_id} "
            f"({index}/{total})...",
            flush=True,
        )

        max_attempts = 4
        result = None

        for attempt in range(max_attempts):

            result = extract_school(
                page,
                escola_id,
            )

            if result != "403":
                break

            wait_seconds = 30 * (attempt + 1)

            print(
                f"  HTTP 403. "
                f"Aguardando {wait_seconds}s...",
                flush=True,
            )

            time.sleep(wait_seconds)

        # Continua para a próxima escola
        if result == "403":
            print(
                "  Ainda retornando 403. "
                "Pulando escola.",
                flush=True,
            )
            continue

        if not result:
            print(
                "  Não foi possível obter os dados.",
                flush=True,
            )
            continue

        escola, url, d1, d2, d3, d4, media = result

        rows.append([
            escola_id,
            escola,
            url,
            d1,
            d2,
            d3,
            d4,
            media,
        ])

        print(
            f"  {escola} | "
            f"D1={d1} | "
            f"D2={d2} | "
            f"D3={d3} | "
            f"D4={d4} | "
            f"Média={media}",
            flush=True,
        )

        # Intervalo aleatório entre requisições
        time.sleep(
            random.uniform(2.0, 5.0)
        )

    browser.close()


# Gera o CSV em memória
output = io.StringIO()

writer = csv.writer(output)
writer.writerows(rows)

print("\n========== CSV ==========\n")
print(output.getvalue())
print("========== FIM CSV ==========")