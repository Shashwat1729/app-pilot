"""Turning paper-like inputs (receipt photos, spreadsheet rows) into the typed inputs a skill needs.

AppPilot never lets an extraction guess slip silently into a form: every field carries a confidence, and anything below the
threshold or contradicting another field (e.g. line items that do not add up to the total) routes the document to human review.
"""
