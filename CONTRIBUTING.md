# Contributing to DocMarshal

Reproduce issues with fictional data in the temporary demo or an isolated workspace. Describe the Windows version, display scaling, DocMarshal version, expected behavior and exact steps. Keep company names, employees, paths, PDFs, databases, audit files and live configuration out of reports and commits.

For changes, include a regression test that exercises the behavior. File operations need a failure case and checks that original bytes survive. Database changes need a pre-existing database and a rollback case. UI changes should include a keyboard check and a small-window screenshot using synthetic examples.

Follow the [build guide](docs/ARCHITECTURE.md). Run the complete Windows suite and compilation checks. Describe any equipment or environment you could not verify. Propose a focused pull request and include user-facing changes in the change log.
