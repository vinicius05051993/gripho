import csv
import io

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError


BASE_URL = "https://forms.maplebear.com.br/portal_qa/resultado/{}/"


rows = [
    [
        "escola_id",
        "escola",
        "D1",
        "D2",
        "D3",
        "D4",
    ]
]


with sync_playwright() as p:

    browser = p.chromium.launch(
        headless=True
    )

    page = browser.new_page()

    for escola_id in range(1, 1001):

        url = BASE_URL.format(escola_id)

        try:
            print(
                f"Consultando escola {escola_id}/1000...",
                flush=True
            )

            response = page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=30000
            )

            # Página não encontrada
            if response is None or response.status >= 400:
                print(
                    f"  HTTP {response.status if response else 'N/A'}",
                    flush=True
                )
                continue

            # Aguarda os scores aparecerem na página.
            page.locator(
                ".domain-score-value"
            ).first.wait_for(
                state="visible",
                timeout=15000
            )

            # Nome da escola
            escola_element = page.locator(
                ".school-details h3"
            ).first

            escola = escola_element.inner_text().strip()

            # Notas
            scores = page.locator(
                ".domain-score-value"
            )

            values = []

            for i in range(
                min(scores.count(), 4)
            ):
                values.append(
                    scores.nth(i).inner_text().strip()
                )

            # Garantir exatamente 4 domínios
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

            print(
                f"  {escola} | "
                f"D1={values[0]} | "
                f"D2={values[1]} | "
                f"D3={values[2]} | "
                f"D4={values[3]}",
                flush=True
            )

        except PlaywrightTimeoutError:
            print(
                f"  Timeout aguardando dados da escola {escola_id}",
                flush=True
            )

        except Exception as e:
            print(
                f"  Erro na escola {escola_id}: {e}",
                flush=True
            )

    browser.close()


# Gera CSV em memória
output = io.StringIO()

writer = csv.writer(output)
writer.writerows(rows)

print("\n========== CSV ==========\n")
print(output.getvalue())
print("========== FIM CSV ==========")