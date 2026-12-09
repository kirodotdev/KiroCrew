import LeanCase.Spec2
import LeanCase.Proofs.A3
namespace LeanCase.Proofs
open LeanCase Hedge

/-- Node count of a hedge. -/
def size (h : Hedge) : Nat := h.leaves + h.forks

/-- Every token adds exactly one node to the stack. -/
theorem run_size : ∀ (ts : List Tok) (st st' : List Hedge),
    run ts st = some st' → (st'.map size).sum = (st.map size).sum + ts.length := by
  intro ts
  induction ts with
  | nil => intro st st' h; simp [run] at h; subst h; simp
  | cons t ts ih =>
    intro st st' h
    cases t with
    | lit n =>
      have := ih _ _ h
      simp [size, leaves, forks] at this ⊢; omega
    | join =>
      match st, h with
      | r :: l :: st, h =>
        have := ih _ _ h
        simp [size, leaves, forks] at this ⊢; omega

theorem B3 : B3_stmt := by
  intro h ts hts hdec
  unfold decode at hdec
  rw [A3] at hdec
  split at hdec
  · rename_i h' hrun
    have := run_size _ _ _ hrun
    simp at hdec
    subst hdec
    simp at this
    exact hts this
  · simp at hdec
