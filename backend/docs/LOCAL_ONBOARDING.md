# Local development onboarding

Use synthetic data only. This flow is available only when the backend runs with
`APP_ENV=development`. The bootstrap token is one-time and must be set in the
backend's ignored `.env`; never commit it or put it in a URL.

1. Start PostgreSQL. In `backend/.env`, set `APP_ENV=development`,
   `DATABASE_URL`, `GOOGLE_CLIENT_IDS`, and a high-entropy
   `PLATFORM_ADMIN_BOOTSTRAP_TOKEN`. In `frontend/.env.local`, set
   `NEXT_PUBLIC_GOOGLE_CLIENT_ID` to the matching registered web client ID and
   `NEXT_PUBLIC_API_BASE_URL=http://localhost:8000` so local auth cookies use
   the same site as the frontend.
2. Start the backend:

   ```sh
   cd backend
   source .venv/bin/activate
   alembic upgrade head
   uvicorn app.main:app --reload
   ```

3. In another terminal, start the frontend with `cd frontend && npm run dev`.
4. Open `http://localhost:3000/login`, enter the configured bootstrap token in
   **Local platform setup token**, then choose **Continue with Google** using
   the Google account that should own the workspace. The server verifies the
   Google token, challenge state, and nonce before claiming the one-time admin
   bootstrap. The token field clears after the login request.
5. On `http://localhost:3000`, open browser developer tools
   and run this in the Console, replacing the email with the exact Google
   account email shown by Google:

   ```js
   const result = await fetch("http://localhost:8000/v1/tenants", {
     method: "POST",
     credentials: "include",
     headers: { "Content-Type": "application/json" },
     body: JSON.stringify({
       name: "LOCAL TEST HOSPITAL (SYNTHETIC DATA ONLY)",
       timezone: "Asia/Kolkata",
       initial_admin_email: "the-same-verified-google-email@example.com"
     })
   });
   const invitation = await result.json();
   console.log(result.status, invitation);
   ```

   Expect HTTP 201. The response contains the one-time `invitation_code`,
   hospital ID, and seven-day expiry. Keep it local; it contains the secret
   invitation code.
6. Open `http://localhost:3000/login?invitation=<invitation_code>` and choose
   **Continue with Google** using the exact same verified email. The invitation
   is single-use and email-bound; successful login creates the
   `hospital_admin` membership for the local test hospital.
7. Verify in the same frontend browser console with
   `await (await fetch("http://localhost:8000/v1/auth/me", {credentials:"include"})).json()`.
   The response should include the local hospital and `hospital_admin`
   membership. The platform admin flag should also be true.

After the initial bootstrap is redeemed, remove
`PLATFORM_ADMIN_BOOTSTRAP_TOKEN` from `backend/.env`. Do not copy a live patient
record into this local test tenant.
