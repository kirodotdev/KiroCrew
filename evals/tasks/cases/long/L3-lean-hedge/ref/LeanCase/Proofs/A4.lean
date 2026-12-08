import LeanCase.Proofs.A3
namespace LeanCase.Proofs
open LeanCase Hedge

theorem A4 : A4_stmt := by
  intro h
  have := A3 h [] []
  simp only [List.append_nil] at this
  simp [decode, this, run]
