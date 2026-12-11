# Regression after a bad deploy
tags: deploy, rollback, release, regression, version

## Symptoms
- The alert started shortly after a deploy
- New error patterns appear together with the new version

## Fix
1. Roll back to the previous stable version: `kubectl rollout undo deployment/<service>`
2. Confirm the error rate returns to normal within 5 min.
3. Mark the bad version and block re-deploying it in CI.
4. In the postmortem, write down what the tests missed.
