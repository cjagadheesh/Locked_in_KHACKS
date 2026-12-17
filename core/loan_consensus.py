"""Loan routing policy, separate from the underlying credit and risk assessments."""
VERSION = 'loan-consensus-v1'


def decide(credit):
    primary = credit['outcome']
    second = credit.get('second_opinion')
    if not second or primary not in ('Approve', 'Decline') or primary != second['band']:
        return 'review', 'Your application needs an independent human review.'
    if primary == 'Approve':
        return 'approved', 'Both credit models support approving your application.'
    return 'rejected', 'Both credit models support rejecting your application.'
