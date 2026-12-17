# Mintzs customer portal

The customer interface for the fictional Mintzs Bank demonstration. It uses the banking backend in the sibling `bank-portal` folder, so customer applications and challenges are visible to bank staff. The portal does not connect directly to Sudhaar AI and does not invent model assessments.

## Start locally

1. Start the backend from `bank-portal` using its README.
2. In this folder, run `npm install`, then `npm run dev`.
3. Open http://localhost:5174/.

The shared demo username is `customer` and password is `MintzsCustomer123!`; select a fictional customer ID. These intentionally shared credentials are for synthetic data only and are not suitable for real customers.

Bank staff can view applications and challenges in the bank portal. New loan applications and challenges are persisted by the shared SQLite-backed bank service. Actual AI explanations require a future integration.
