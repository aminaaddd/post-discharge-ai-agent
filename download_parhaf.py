"""
download_parhaf.py : download the PARHAF reports and save them as .txt files.

PARHAF is a set of FICTIONAL French hospital reports, made by the Health Data Hub.
It is free to use (license CC BY 4.0 / Etalab 2.0).

On Hugging Face, PARHAF is a table:
  - one row = one fictional patient
  - each patient has several documents: CRH, CRO, CRC, ANAPATH...

We only want the CRH (compte rendu d'hospitalisation = discharge report).
We save each one in a folder named after its specialty, like this:

    PARHAF/standalone/CARDIOLOGIE/CARDIOLOGIE-00001_CRH.txt
    PARHAF/standalone/PNEUMOLOGIE/PNEUMOLOGIE-00012_CRH.txt

extraction.py then reads these files.

Install once:  pip install datasets
Run once:      python download_parhaf.py
"""

import os
from datasets import load_dataset     # the Hugging Face library to download datasets

# The folder where we save the .txt files
OUTPUT_FOLDER = os.path.join("PARHAF", "standalone")


def main():
    print("Downloading PARHAF from Hugging Face (only slow the first time)...")
    dataset = load_dataset("HealthDataHub/PARHAF")

    count = 0                                     # how many files we saved

    # Look at each patient, one by one
    for patient in dataset["train"]:
        documents = patient["documents"]
        # documents["type"] is a list like ["CRH", "CRO"]
        # documents["text"] is the list of texts, in the same order

        # The folder for this patient's specialty, e.g. PARHAF/standalone/CARDIOLOGIE
        folder = os.path.join(OUTPUT_FOLDER, patient["specialty"])

        number_of_crh = 0                         # how many CRH this patient has

        for i in range(len(documents["type"])):
            doc_type = documents["type"][i]
            text = documents["text"][i]

            # Keep only the discharge reports, and skip empty texts
            if doc_type != "CRH" or not text:
                continue

            number_of_crh = number_of_crh + 1

            # File name. If a patient has 2 CRH, the second one gets "_2"
            if number_of_crh == 1:
                file_name = patient["id"] + "_CRH.txt"
            else:
                file_name = patient["id"] + "_" + str(number_of_crh) + "_CRH.txt"

            # Create the folder if it doesn't exist, then write the file
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, file_name), "w", encoding="utf-8") as f:
                f.write(text)

            count = count + 1

    print(count, "discharge reports saved in", OUTPUT_FOLDER)


# This runs main() when you type "python download_parhaf.py"
if __name__ == "__main__":
    main()
