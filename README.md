# shopify

Small, practical tools for Shopify stores. Each project lives in its own folder with its own README.

| Project | What it does | Stack |
| --- | --- | --- |
| [seo-checker](seo-checker/) | Crawls a store and reports SEO issues (titles, meta descriptions, H1s, image alt text, broken internal links) as a CSV. | Python 3.10+, standard library only |

## Development

```sh
pip install ruff
ruff check .
python -m unittest discover -s seo-checker/tests
```

CI runs the same checks on every push and pull request.
