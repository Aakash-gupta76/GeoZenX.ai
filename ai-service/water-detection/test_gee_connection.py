import os
import ee
from dotenv import load_dotenv

load_dotenv()

PROJECT_ID = os.getenv("GEE_PROJECT_ID")

if not PROJECT_ID:
    raise ValueError("GEE_PROJECT_ID missing from .env")

try:
    print("Connecting to Google Earth Engine...")

    ee.Initialize(project=PROJECT_ID)

    message = ee.String(
        "GeoZenX.ai successfully connected to Google Earth Engine!"
    ).getInfo()

    print(message)

except Exception as error:
    print("GEE connection failed:")
    print(error)