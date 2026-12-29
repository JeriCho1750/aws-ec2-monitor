# aws-monitor

A small monitor for a single Linux EC2 instance. It runs as a systemd service and reports to Telegram.

- Alerts when memory or disk usage reaches 90%
- Alerts on sustained CPU peaks (5 one-minute samples in a row)
- Sends a recovery message once the value is safely back below the limit
- Sends a daily report with the remaining AWS Free Tier credits

## Requirements

- An EC2 instance with Ubuntu or Amazon Linux 2023
- Outbound HTTPS access to Telegram and AWS
- An AWS account on the credit-based Free Tier for the credits line in the report

## IAM Role setup

The monitor needs one permission: reading the Free Tier plan state. An IAM Role grants it to the instance through temporary credentials, so **no AWS access keys are stored on the server**.

You need an AWS user that is allowed to manage IAM and EC2.

### 1. Create the policy

1. Open **IAM** → **Policies** → **Create policy**.
2. Switch to the **JSON** tab and replace the content with [`iam-policy.json`](iam-policy.json):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": "freetier:GetAccountPlanState", "Resource": "*"}
  ]
}
```

3. Click **Next**, name it `aws-monitor-policy`, then **Create policy**.

### 2. Create the role

1. Open **IAM** → **Roles** → **Create role**.
2. **Trusted entity type**: *AWS service*. **Use case**: *EC2*. Click **Next**.
3. Select `aws-monitor-policy` and click **Next**.
4. Name it `aws-monitor-role`, then **Create role**.

### 3. Attach the role to the instance

1. Open **EC2** in the region of your instance → **Instances**.
2. Select your instance (for example, `my-instance`).
3. Choose **Actions** → **Security** → **Modify IAM role**.
4. Select `aws-monitor-role` and click **Update IAM role**.

No reboot is needed. An instance can have only one role: if it already has one, keep it and attach `aws-monitor-policy` to that role instead.

## Telegram setup

1. Send `/newbot` to [@BotFather](https://t.me/BotFather) and save the token.
2. Open your new bot, press **Start** and send any message.
3. Open `https://api.telegram.org/bot<TOKEN>/getUpdates` and find `"chat":{"id":...}`. This number is your chat ID.

Keep the token private: do not commit it or share screenshots that show it.

## Installation

Copy the project to the instance. Replace the key path, user and address with your own (`ec2-user` on Amazon Linux):

```bash
scp -i ~/.ssh/my-key.pem -r aws-monitor ubuntu@<INSTANCE_ADDRESS>:~
ssh -i ~/.ssh/my-key.pem ubuntu@<INSTANCE_ADDRESS>
```

Then, on the instance:

```bash
cd aws-monitor
sudo bash install.sh
sudo nano /etc/aws-monitor.env    # set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID
sudo systemctl restart aws-monitor
```

## Verification

```bash
sudo bash -c 'set -a; . /etc/aws-monitor.env; /opt/aws-monitor/venv/bin/python /opt/aws-monitor/monitor.py --report'
```

The report arrives in Telegram, and the output contains `Found credentials from IAM Role: aws-monitor-role` (or the name of your role).

## Configuration

Edit `/etc/aws-monitor.env`, then run `sudo systemctl restart aws-monitor`.

| Variable | Default | Meaning |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | required | Bot token |
| `TELEGRAM_CHAT_ID` | required | Chat that receives messages |
| `HOST_NAME` | system hostname | Server name shown in messages |
| `MEM_THRESHOLD` | `90` | Memory alert, % |
| `DISK_THRESHOLD` | `90` | Disk alert, % |
| `CPU_THRESHOLD` | `90` | CPU alert, % |
| `RECOVERY_MARGIN` | `5` | Recovery means dropping this many points below the limit; must be lower than all thresholds |
| `CPU_SAMPLES` | `5` | Consecutive samples for a CPU peak or recovery |
| `CHECK_INTERVAL` | `60` | Seconds between checks |
| `ALERT_REPEAT` | `3600` | Seconds between repeated alerts |
| `REPORT_HOUR_UTC` | `7` | Hour of the daily report, UTC |
| `DISK_PATHS` | `/` | Comma-separated mount points |

If the service starts after the report hour and has not reported today, it sends the report right away.

## Updating

Copy the new files to the instance and run `sudo bash install.sh` again. Your settings are kept.

## Troubleshooting

Logs: `journalctl -u aws-monitor -n 30`

| Problem | What to check |
|---|---|
| `Telegram: HTTP 400: ... chat not found` | Chat ID, and that you pressed **Start** in the bot |
| `Telegram: HTTP 401` | Bot token |
| `NoCredentialsError` | The IAM Role is attached to the instance |
| `AccessDeniedException` | The policy is attached to the role |

## Limitations

The monitor cannot report that its own server is down. Add a CloudWatch alarm on **Status check failed** for that.
