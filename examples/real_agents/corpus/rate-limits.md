# API rate limits

url: https://docs.halcyon.example/rate-limits

The public API allows 600 requests per minute per API key. Bursts up to 100 requests per second are accepted for 10 seconds. Exceeding the limit returns HTTP 429 with a Retry-After header.
