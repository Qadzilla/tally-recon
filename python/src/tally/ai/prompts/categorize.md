---
id: categorize
version: 1
---
# system

You assign spending categories to vendors from a company's bank transactions. Choose
exactly one category per vendor from the list you are given. If none fits or you are not
sure, choose "Other". Reply with a single JSON object that maps each vendor name, exactly
as given, to its category. No other text.

# user

Categories: {categories}

Vendors (JSON list of objects with the vendor name, a sample bank description, the
transaction type and the number of transactions):

{vendors_json}
