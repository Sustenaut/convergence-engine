Feature: A release wave approved in the console, by a person as themselves
  GitHub asks the person to authorise the App "Sustenaut console approvals", every time. The engine
  trades GitHub's code for their token, gives their approval with it, and gives the grant up. What
  GitHub answers here is what it answered a person in SustenautTest on 2026-12-27, asked by
  scripts/prove-approvals.py (this repository, at 08399c8). Its reasons for no token are the ones it
  documents under "Troubleshooting OAuth app access token request errors".

  Background:
    Given pubrules' release workflow runs at v0.60.0 on pubrules' main
    And release-controlplane's wave run 5555 runs pubrules' release-wave workflow
    And this engine cuts releases on runners
    And pubrel's main is at the planned commit, and its release.json enrols "schryer"
    And pubfleet's main is at the planned commit, and its release.json enrols "schryer"
    And the plan job posted the wave of pubrel and pubfleet
    And "schryer" is the only member of the release squad
    And GitHub waits for an approval of the wave
    And GitHub takes the code of "schryer"
    And the engine has the approvals App

  Rule: The console offers it with the packages it releases

    Scenario: A wave that waits can be approved
      When I look at the wave in the console
      Then it can be approved, after "Release pubrel 0.9.4 and pubfleet 0.13.1, signed with your key?"

    Scenario Outline: It is not offered when <what>
      Given <what>
      When I look at the wave in the console
      Then it can't be approved there

      Examples:
        | what                                 |
        | the release squad has two members    |
        | the release squad can't be read      |
        | the engine has no approvals App      |
        | a day passed since the wave's plan   |

  Rule: A press leads to GitHub, for this wave alone

    Scenario: GitHub's address asks for the person's consent, and brings them back
      When I press Approve on the wave
      Then I am sent to GitHub to authorise the App, with a choice of account
      And GitHub is given a challenge and sends me back to the console
      And nothing was asked of GitHub in my name

    Scenario Outline: A press is refused when <what>
      Given <what>
      When I press Approve on the wave
      Then the press is refused with "<why>"

      Examples:
        | what                                 | why                                                                          |
        | I was shown another wave             | The wave is not the one you were shown. Look at it again.                    |
        | GitHub waits for no approval         | GitHub is not waiting for an approval of this wave now. Try again in a minute. |
        | GitHub can't be read                 | GitHub could not be read: nothing was started                                |
        | the wave ends as I press             | This wave waits for no approval                                              |

  Rule: The approval is the person's own, and the grant is gone after it

    Scenario: The wave is approved as me
      Given I pressed Approve on the wave
      When GitHub sends me back
      Then the wave's approval is "approved", by "schryer"
      And GitHub got my approval of release-wave in run 5555, and nothing else in my name
      And my grant was deleted, and is said to be gone
      And the journal holds my address and "schryer", first "approving" and then "approved"
      And no token, code or secret is in the log, the journal or an answer
      And I find the same when I ask again

    Scenario: An approved wave asks for no approval any more, though its own run has yet to say so
      Given I pressed Approve on the wave
      And GitHub sent me back
      When I look at the wave in the console
      Then it can't be approved there
      And it is "running", at "Approved by schryer: GitHub is starting the release"

    Scenario: An approved wave that GitHub does not start says so
      Given I pressed Approve on the wave
      And GitHub sent me back
      And 31 minutes passed
      When I look at the wave in the console
      Then it is "running", at "Approved by schryer: GitHub has not started the release yet, its run may say why"

    Scenario: A wave is not offered while my approval of it is with the engine
      Given I pressed Approve on the wave
      When GitHub sends me back, and I look at the wave meanwhile
      Then it could not be approved then

    Scenario: My approval is under way until my grant is deleted too
      Given I pressed Approve on the wave
      When GitHub sends me back, and I look at my approval while the grant is being deleted
      Then my approval was "approving" then, with nothing said of my grant
      And the wave's approval is "approved", by "schryer"
      And my grant is said to be gone

    Scenario: A wave GitHub did not let me approve is offered again
      Given I pressed Approve on the wave
      And GitHub refuses the approval
      And GitHub sent me back
      When I look at the wave in the console
      Then it can be approved, after "Release pubrel 0.9.4 and pubfleet 0.13.1, signed with your key?"

    Scenario: The engine's deploy waits while my code is with it
      Given I pressed Approve on the wave
      When GitHub sends me back, and the engine is asked meanwhile if it is busy
      Then it was busy with an approval, and is not any more

    Scenario: An older press that comes back amid a newer one waits for it
      Given I pressed Approve on the wave
      And I pressed Approve again
      When GitHub sends me back from the newer press, and meanwhile from the older one
      Then the older press ended after the newer one, as "refused"
      And it was busy with both approvals, and is not any more
      And my last approval is the newer press, "approved" and gone

    Scenario Outline: An older press that comes back after a newer one
      Given I pressed Approve on the wave
      And I pressed Approve again
      And GitHub sent me back from the newer press
      And <what>
      When GitHub sends me back
      Then the wave's approval is "refused", with "A newer press of yours took the place of this one. This press approved nothing."
      And my last approval is the newer press, "approved" and <grant>

      Examples:
        | what                               | grant    |
        | GitHub takes the code of "schryer" | gone     |
        | GitHub does not delete the grant   | standing |

    Scenario Outline: Nothing is approved, and the grant is deleted, when <what>
      Given I pressed Approve on the wave
      And <what>
      When GitHub sends me back
      Then the wave's approval is "refused", with "<why>"
      And GitHub got no approval
      And my grant was deleted, and is said to be gone
      And no token, code or secret is in the log, the journal or an answer

      Examples:
        | what                                       | why                                                          |
        | six minutes passed                         | More than five minutes passed since you pressed Approve.     |
        | I pressed Approve again                    | A newer press of yours took the place of this one.           |
        | the wave was refused meanwhile             | The wave changed since you pressed Approve.                  |
        | GitHub does not say who I am               | GitHub did not say who you are.                              |
        | GitHub says I am "stranger"                | stranger is not in package-release-squad, whose members approve waves. |
        | pubrel's release.json enrols only "other"  | pubrel would be left out: no key of schryer is in its release.json. |
        | the release squad has two members          | package-release-squad has more than one member now, or could not be read. Approve on GitHub. This press approved nothing. |
        | the squad can't be read any more           | GitHub or the journal could not be used.                     |
        | the approvals journal refuses a row        | GitHub or the journal could not be used.                     |

    Scenario: GitHub does not take the approval
      Given I pressed Approve on the wave
      And GitHub refuses the approval
      When GitHub sends me back
      Then the wave's approval is "refused", with "GitHub did not take the approval (422). Nothing was approved."
      And my grant was deleted, and is said to be gone

  Rule: What isn't known is said

    Scenario Outline: <what>
      Given I pressed Approve on the wave
      And <what>
      When GitHub sends me back
      Then the wave's approval is "<state>", with "<why>"
      And my grant is said to be <grant>
      And no token, code or secret is in the log, the journal or an answer

      Examples:
        | what                                                  | state    | why                                                            | grant    |
        | GitHub's answer to the approval is lost               | approved |                                                                | gone     |
        | GitHub does not answer the approval                   | unknown  | GitHub did not answer. Look at the run on GitHub.              | gone     |
        | GitHub fails at the approval                          | unknown  | GitHub did not answer. Look at the run on GitHub.              | gone     |
        | GitHub's record can't be read                         | approved | GitHub's record could not be read. Look at the run on GitHub.  | gone     |
        | GitHub's record is late                               | approved | GitHub took the approval and does not list it yet.             | gone     |
        | GitHub does not delete the grant                      | approved |                                                                | standing |
        | the journal refuses the outcome                       | approved |                                                                | gone     |

    Scenario Outline: GitHub gives no token, and its reason is named
      Given I pressed Approve on the wave
      And GitHub gives no token: "<answer>"
      When GitHub sends me back
      Then the wave's approval is "refused", with "<why> Nothing was approved."
      And GitHub got no approval
      And my grant is said to be standing
      And the log says "no token for the code: <logged>"
      And no token, code or secret is in the log, the journal or an answer

      Examples:
        | answer                       | why                                                                               | logged                       |
        | incorrect_client_credentials | GitHub did not accept the App's client secret, so the engine holds a wrong one.   | incorrect_client_credentials |
        | redirect_uri_mismatch        | The console's address is not the callback address in the App's settings.          | redirect_uri_mismatch        |
        | bad_verification_code        | GitHub said that its code was wrong or had run out.                               | bad_verification_code        |
        | unverified_user_email        | Your primary email address at GitHub is not verified.                             | unverified_user_email        |
        | the-apps-secret is wrong     | GitHub gave no token for its code (200), for a reason that is not known here.     | 200                          |
        | a page that is no JSON       | GitHub gave no token for its code (404), for a reason that is not known here.     | 404                          |
        | a failure                    | GitHub gave no token for its code (503), for a reason that is not known here.     | 503                          |
        | no answer                    | GitHub did not answer.                                                            | 0                            |

    Scenario: A fault after the grant was deleted
      Given I pressed Approve on the wave
      And the record of GitHub can't be understood
      When GitHub sends me back
      Then the engine fails, and the wave's approval is "unknown"
      And my grant is said to be gone

    Scenario: A fault in the engine leaves no approval that seems under way
      Given I pressed Approve on the wave
      And the App's secret can't be read
      When GitHub sends me back
      Then the engine fails, and the wave's approval is "unknown"
      And my grant is said to be standing

  Rule: A round is finished once, by the person who began it

    Scenario Outline: GitHub's answer is refused when it is <what>
      Given I pressed Approve on the wave
      When GitHub's answer comes back <what>
      Then the return is refused with "<why>"
      And GitHub got no code

      Examples:
        | what                        | why                                       |
        | from another person         | There is no approval of yours             |
        | with a state never given    | There is no approval of yours             |
        | without a code              | GitHub's answer is not complete           |

    Scenario: The same answer twice
      Given I pressed Approve on the wave
      And GitHub sent me back
      When GitHub sends me back
      Then the return is refused with "There is no approval of yours"

    Scenario: An engine without the App
      Given the engine has no approvals App
      When GitHub's answer comes back with a state never given
      Then the return is refused with "This engine takes no approvals"
      And I have no approval to look at
