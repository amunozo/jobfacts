"""The scout (experimental, version 1): after the daily update, for one person described by a
private profile file, gather the new postings that pass that person's hard filters, ask a chat
model for a fit verdict on each (with supporting sentence ids, turned into verbatim quotes by
code), store the verdicts, and show them on a `/scout` page where the owner marks each yes or
no. No web browsing, no application drafts, no submitting.
"""
