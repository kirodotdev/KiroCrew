# Where no prebuilt speech recogniser exists, voice names what works first

Summary: Where no prebuilt speech recogniser exists (the Intel Mac desktop app included), Settings, the mic prompt and `kirocrew doctor` name "Transcribe (AWS)" or turning voice off first and the C++ compiler and CMake step only for a pip install; the default provider and Apple Speech are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

Where no prebuilt speech recogniser exists (the Intel Mac desktop app included), Settings, the mic prompt and `kirocrew doctor` name "Transcribe (AWS)" or turning voice off first, and the C++ compiler and CMake step only for a pip install; the default provider is unchanged, and Apple Speech is not changed by this entry.

## Why

- The desktop app cannot install a package into itself, so the compiler and CMake step could not succeed there: installing both changed nothing.
- The Intel Mac desktop backend ships without the local recogniser but with the AWS client, so Amazon Transcribe works there.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43362#issuecomment-7321160328 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/43362 -- the issue.
