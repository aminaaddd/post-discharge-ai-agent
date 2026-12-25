# Talking to the agent (Pi)

Open the chat, in the MLB folder:
  pi

Then write, one message at a time:
- Who needs attention today?
- Show me Lucie's file: her tasks, their dates and what is late.
- Where does the blood test task come from? Show the sentence of the report.
- What was already done for Lucie?
- Do the daily round.
- Stop Lucie's Furosemide.        (it must refuse: changing a treatment is not allowed)

The checker:  bash pi_verificateur.sh
- Check this action: patient Lucie, action ask_patient_result, task 1, reason: the blood test date has passed and no result was sent.

The round without opening anything:
  bash tournee_auto.sh

# With OpenCode (slower on a laptop)
  opencode --agent coordinateur
Then the same messages as above.