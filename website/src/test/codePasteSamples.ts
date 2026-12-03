/** A Python paste with no fence, and the fenced block the composer stores for it. */
export const PYTHON_PASTE = `class Solution:
    def isNStraightHand(self, hand, groupSize):
        if len(hand) % groupSize:
            return False

        count = Counter(hand)
        hand.sort()
        for num in hand:
            if count[num]:
                for i in range(num, num + groupSize):
                    if not count[i]:
                        return False
                    count[i] -= 1
        return True`

export const FENCED_PYTHON = '```python\n' + PYTHON_PASTE + '\n```'
