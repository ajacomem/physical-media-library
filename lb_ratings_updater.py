#!/usr/bin/env python3
"""
Letterboxd Rating Updater for Angel's Physical Media Library
-------------------------------------------------------------
Reads data.json, fetches the real community average rating from
Letterboxd for each title, and writes an updated data.json.

Requirements:
    pip install requests beautifulsoup4

Usage:
    python lb_ratings_updater.py data.json
    python lb_ratings_updater.py data.json --output updated_data.json
    python lb_ratings_updater.py data.json --dry-run
"""

import json
import re
import sys
import time
import argparse
import unicodedata
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# --- Config ---
DELAY_SECONDS = 1.5          # be polite to Letterboxd
SEARCH_DELAY = 2.0           # slightly longer for search fallback
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def slugify(title: str, year: int | None = None) -> str:
    """
    Convert a film title to a Letterboxd-style slug.
    e.g. "The Godfather" -> "the-godfather"
         "8 1/2" -> "8-1-2"
         "WALL-E" -> "wall-e"
    """
    s = title.lower().strip()

    # Normalize unicode (accented chars -> ascii where possible)
    s = unicodedata.normalize("NFKD", s)
    s = s.encode("ascii", "ignore").decode("ascii")

    # Replace common punctuation
    s = s.replace("&", "and")
    s = s.replace("'", "")
    s = s.replace("'", "")
    s = s.replace("'", "")

    # Replace non-alphanumeric with hyphens
    s = re.sub(r"[^a-z0-9]+", "-", s)

    # Collapse multiple hyphens, strip leading/trailing
    s = re.sub(r"-+", "-", s).strip("-")

    return s


# Some titles have known slug overrides that don't follow the formula.
# Add entries here if the script can't find a film automatically.
SLUG_OVERRIDES = {
    # "Title (Year)": "letterboxd-slug",
    # Examples:
    "8 1/2 (1963)": "8-half",
    "8½ (1963)": "8-half",
    "WALL-E (2008)": "wall-e",
    "WALL·E (2008)": "wall-e",
    "Él (1953)": "el",
    "Se7en (1995)": "se7en",
    "Yi Yi (2000)": "yi-yi",
    "RoboCop (1987)": "robocop",
    "Léon: The Professional (1994)": "leon",
    "Spider-Man: Into the Spider-Verse (2018)": "spider-man-into-the-spider-verse",
    "Spider-Man: Across the Spider-Verse (2023)": "spider-man-across-the-spider-verse",
    "Puss in Boots: The Last Wish (2022)": "puss-in-boots-the-last-wish",
    "Teenage Mutant Ninja Turtles (1990)": "teenage-mutant-ninja-turtles",
    "Dr. Strangelove (1964)": "dr-strangelove-or-how-i-learned-to-stop-worrying-and-love-the-bomb",
    "Pan's Labyrinth (2006)": "pans-labyrinth",
    "Singin' in the Rain (1952)": "singin-in-the-rain",
    "Schindler's List (1993)": "schindlers-list",
    "The 40-Year-Old Virgin (2005)": "the-40-year-old-virgin",
    "Tár (2022)": "tar-2022",
    "Amélie (2001)": "amelie",
    "Crouching Tiger, Hidden Dragon (2000)": "crouching-tiger-hidden-dragon",
    "Who Framed Roger Rabbit (1988)": "who-framed-roger-rabbit",
    "Shaun of the Dead (2004)": "shaun-of-the-dead",
    "Godzilla Minus One (2023)": "godzilla-minus-one",
    "KPop Demon Hunters (2024)": "kpop-demon-hunters",
}


def get_override_slug(title: str, year: int | None) -> str | None:
    """Check if we have a manual slug override for this title."""
    key = f"{title} ({year})" if year else title
    return SLUG_OVERRIDES.get(key)


def fetch_rating_from_page(slug: str) -> dict | None:
    """
    Fetch a Letterboxd film page and extract the average rating.
    Returns {"rating": float, "slug": str} or None if not found.
    """
    url = f"https://letterboxd.com/film/{slug}/"
    try:
        resp = SESSION.get(url, timeout=15)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"    [HTTP ERROR] {e}")
        return None

    soup = BeautifulSoup(resp.text, "html.parser")

    # Method 1: twitter:data2 meta tag
    # <meta name="twitter:data2" content="4.13 out of 5">
    meta = soup.find("meta", {"name": "twitter:data2"})
    if meta and meta.get("content"):
        content = meta["content"]
        match = re.search(r"([\d.]+)\s+out of\s+5", content)
        if match:
            return {"rating": round(float(match.group(1)), 2), "slug": slug}

    # Method 2: schema.org JSON-LD aggregateRating
    for script in soup.find_all("script", {"type": "application/ld+json"}):
        try:
            ld = json.loads(script.string)
            if isinstance(ld, dict) and "aggregateRating" in ld:
                val = ld["aggregateRating"].get("ratingValue")
                if val:
                    return {"rating": round(float(val), 2), "slug": slug}
        except (json.JSONDecodeError, ValueError):
            continue

    # Method 3: the rating text in the page body
    # Sometimes shown as a weighted average in a specific element
    rating_el = soup.select_one("a.display-rating .average-rating")
    if rating_el:
        try:
            return {"rating": round(float(rating_el.text.strip()), 2), "slug": slug}
        except ValueError:
            pass

    # Page exists but no rating found (maybe too few ratings)
    return {"rating": None, "slug": slug}


def search_letterboxd(title: str, year: int | None = None) -> str | None:
    """
    Use Letterboxd's autocomplete endpoint to find the correct slug.
    Returns the slug or None.
    """
    query = title
    url = "https://letterboxd.com/s/autocompletefilm"
    try:
        resp = SESSION.get(url, params={"q": query}, timeout=15)
        resp.raise_for_status()
    except requests.RequestException:
        return None

    # The response is HTML with film results
    soup = BeautifulSoup(resp.text, "html.parser")

    # Look for <a> tags with data-film-slug or href patterns
    results = soup.select("ul li a")
    for a in results:
        href = a.get("href", "")
        # href looks like /film/the-godfather/
        slug_match = re.match(r"/film/([^/]+)/", href)
        if not slug_match:
            continue

        candidate_slug = slug_match.group(1)

        # Try to match by year if available
        small = a.select_one("small")
        if small and year:
            try:
                result_year = int(small.text.strip())
                if result_year == year:
                    return candidate_slug
            except ValueError:
                pass

    # If no year match, return the first result
    for a in results:
        href = a.get("href", "")
        slug_match = re.match(r"/film/([^/]+)/", href)
        if slug_match:
            return slug_match.group(1)

    return None


def process_catalog(data: list, dry_run: bool = False) -> tuple[list, dict]:
    """
    Process every entry in the catalog, fetch real LB ratings.
    Returns (updated_data, stats).
    """
    stats = {
        "total": len(data),
        "updated": 0,
        "unchanged": 0,
        "not_found": 0,
        "no_rating": 0,
        "errors": 0,
        "skipped_non_film": 0,
        "changes": [],  # list of (title, old, new)
    }

    for i, entry in enumerate(data):
        title = entry.get("title", "Unknown")
        year = entry.get("year")
        entry_type = entry.get("type", "Film")

        # Skip non-film entries (games, TV)
        if entry_type not in ("Film", "Box Set"):
            stats["skipped_non_film"] += 1
            continue

        print(f"[{i+1}/{stats['total']}] {title} ({year})")

        # Get current LB rating
        old_rating = entry.get("ratings", {}).get("lb")

        # Try override slug first, then generated slug
        slug = get_override_slug(title, year)
        if slug:
            print(f"    Using override slug: {slug}")
        else:
            slug = slugify(title)

        # Fetch the rating
        result = fetch_rating_from_page(slug)
        time.sleep(DELAY_SECONDS)

        # If 404, try with year appended (common for remakes)
        if result is None and year:
            slug_with_year = f"{slug}-{year}"
            print(f"    Slug not found, trying: {slug_with_year}")
            result = fetch_rating_from_page(slug_with_year)
            time.sleep(DELAY_SECONDS)

        # If still not found, try search
        if result is None:
            print(f"    Searching Letterboxd for: {title}")
            found_slug = search_letterboxd(title, year)
            time.sleep(SEARCH_DELAY)
            if found_slug:
                print(f"    Found via search: {found_slug}")
                result = fetch_rating_from_page(found_slug)
                time.sleep(DELAY_SECONDS)

        if result is None:
            print(f"    [NOT FOUND] Could not find on Letterboxd")
            stats["not_found"] += 1
            continue

        if result["rating"] is None:
            print(f"    [NO RATING] Page exists but no community rating")
            stats["no_rating"] += 1
            continue

        new_rating = result["rating"]

        if old_rating == new_rating:
            print(f"    Rating unchanged: {new_rating}")
            stats["unchanged"] += 1
        else:
            diff = ""
            if old_rating is not None:
                delta = new_rating - old_rating
                diff = f" (was {old_rating}, delta {delta:+.2f})"
            else:
                diff = f" (was None)"
            print(f"    Rating: {new_rating}{diff}")
            stats["changes"].append((title, old_rating, new_rating))

            if not dry_run:
                if "ratings" not in entry:
                    entry["ratings"] = {}
                entry["ratings"]["lb"] = new_rating

            stats["updated"] += 1

    return data, stats


def main():
    parser = argparse.ArgumentParser(
        description="Update Letterboxd ratings in your physical media catalog"
    )
    parser.add_argument("input", help="Path to data.json")
    parser.add_argument(
        "--output", "-o",
        help="Output path (default: overwrites input)"
    )
    parser.add_argument(
        "--dry-run", "-n",
        action="store_true",
        help="Show what would change without writing"
    )
    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output) if args.output else input_path

    print(f"Reading {input_path}...")
    with open(input_path) as f:
        data = json.load(f)
    print(f"Loaded {len(data)} entries\n")

    data, stats = process_catalog(data, dry_run=args.dry_run)

    # Print summary
    print("\n" + "=" * 60)
    print("SUMMARY")
    print("=" * 60)
    print(f"Total entries:      {stats['total']}")
    print(f"Skipped (non-film): {stats['skipped_non_film']}")
    print(f"Updated:            {stats['updated']}")
    print(f"Unchanged:          {stats['unchanged']}")
    print(f"Not found:          {stats['not_found']}")
    print(f"No rating on page:  {stats['no_rating']}")

    if stats["changes"]:
        print(f"\nRATING CHANGES ({len(stats['changes'])}):")
        print(f"{'Title':<45} {'Old':>6} {'New':>6} {'Delta':>7}")
        print("-" * 70)
        for title, old, new in stats["changes"]:
            old_str = f"{old:.2f}" if old is not None else "  n/a"
            delta = new - old if old is not None else 0
            delta_str = f"{delta:+.2f}" if old is not None else "  new"
            print(f"{title[:44]:<45} {old_str:>6} {new:.2f}{delta_str:>7}")

    if not args.dry_run and stats["updated"] > 0:
        print(f"\nWriting {output_path}...")
        with open(output_path, "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        print("Done.")
    elif args.dry_run:
        print("\n[DRY RUN] No files were modified.")
    else:
        print("\nNo changes to write.")


if __name__ == "__main__":
    main()
