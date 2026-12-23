Feature: The freezes page keeps itself current while a freeze is
  /freezes is drawn by the engine. While a freeze is current it carries a
  clock (#freeze-clock, with the freeze's expected end) and /static/freezes.js,
  which counts the clock down each second and reads the page again every
  20 seconds, or as often as the page asks (data-every: 2 s while one of the
  freeze's Jobs runs), swapping in its newer content, until a read shows no freeze.

  Scenario: The clock counts down to the end, then past it
    Given a freezes page whose freeze ends at "2026-12-22T11:05:39Z"
    When it is "2026-12-22T11:01:07Z"
    Then the clock says "4:32 left"
    When it is "2026-12-22T11:06:44Z"
    Then the clock says "1:05 past its end"

  Scenario: A read swaps in the engine's newer page and keeps reading while the freeze is current
    Given a freezes page whose freeze ends at "2026-12-22T11:05:39Z"
    And the engine's page now says "auth is frozen: frozen" with a clock
    When the page is read again at "2026-12-22T11:01:07Z"
    Then the page says "auth is frozen: frozen"
    And the clock says "4:32 left"
    And it goes on reading

  Scenario: A read that shows no freeze current is the last
    Given a freezes page whose freeze ends at "2026-12-22T11:05:39Z"
    And the engine's page now says "None yet." without a clock
    When the page is read again at "2026-12-22T11:01:07Z"
    Then the page says "None yet."
    And it stops reading

  Scenario Outline: A read that gets no page keeps the page as it is and tries again
    Given a freezes page whose freeze ends at "2026-12-22T11:05:39Z"
    And the engine's read gets <answer>
    When the page is read again at "2026-12-22T11:01:07Z"
    Then the page says "auth is frozen: freezing"
    And it goes on reading

    Examples:
      | answer                  |
      | nothing                 |
      | 502                     |
      | with a sign-in redirect |
      | a page without main     |

  Scenario: Started, it ticks each second and reads every 20 seconds until the freeze ends
    Given a freezes page whose freeze ends at "2026-12-22T11:05:39Z"
    And the engine's page now says "None yet." without a clock
    When the script starts at "2026-12-22T11:01:07Z" and 20 seconds pass
    Then the page was read 1 time
    And the page says "None yet."
    When 40 more seconds pass
    Then the page was read 1 time

  Scenario: While a Job runs the page asks to be read every 2 seconds, and is
    Given a freezes page whose freeze ends at "2026-12-22T11:05:39Z"
    And the engine's page now says "auth admin window: opening" and asks to be read every 2 s
    When the script starts at "2026-12-22T11:01:07Z" and 20 seconds pass
    Then the page was read 1 time
    When 10 more seconds pass
    Then the page was read 6 times
