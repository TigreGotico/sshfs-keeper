# Command line
<!-- agent-hint
covers: each subcommand of sshfs-keeper and its global options
source: sshfs_keeper/main.py, README.md
generated: no
verify: python3 -c 'import re,sys,os,socket,subprocess as S,tempfile,time,pathlib as P;d=tempfile.mkdtemp();s=socket.socket();s.bind(("127.0.0.1",0));p=str(s.getsockname()[1]);s.close();f=lambda x:x.replace("8765",p).replace("/tmp/demo",d+"/demo");B=lambda k,t:re.findall("```"+k+"\n(.*?)```",t,re.S);r=open("README.md").read();e=dict(os.environ,HOME=d);c=P.Path(d,".config/sshfs-keeper");c.mkdir(parents=True);(c/"config.toml").write_text(f(B("toml",r)[0]));m,g=f(B("bash",r)[1]).strip().split("\n");S.run(m,shell=True,env=e);q=S.Popen(g.split(),env=e);time.sleep(6);t=open("docs/cli.md").read();b=B("bash",t);R=lambda x:S.run(x.replace("sshfs-keeper","sshfs-keeper --port "+p),shell=True,env=e,capture_output=True,text=True);o=R(b[0]).stdout;x=R("sshfs-keeper syncs").stderr;h=S.run("sshfs-keeper -h",shell=True,capture_output=True,text=True).stdout;q.terminate();q.wait();C=set(re.findall("^sshfs-keeper ([a-z-]+)",b[1],re.M));sys.exit(o!=B("text",t)[0] or "AttributeError" not in x or C!=set(re.search("{(.*?)}",h)[1].split(",")))'
see: api.md
-->

The `sshfs-keeper` program starts the daemon and controls a running one.

## Example

```bash
sshfs-keeper status
sshfs-keeper syncs --trigger copy
```

With the daemon of the [quickstart](../README.md#quickstart), the output is:

```text
No mounts configured.
{'name': 'copy', 'triggered': True}
```

## Subcommands

```bash
sshfs-keeper start            # run the daemon (the default); takes --check-interval N
sshfs-keeper status           # table of the mounts
sshfs-keeper syncs            # fails, see below; with --trigger NAME, run one job
sshfs-keeper mount NAME       # mount again and reset the backoff
sshfs-keeper unmount NAME     # force an unmount
sshfs-keeper reload           # send SIGHUP to the daemon
sshfs-keeper install-service  # write the service file
```

`sshfs-keeper syncs` without `--trigger` stops with `AttributeError`.
Use `curl http://127.0.0.1:8765/api/syncs` for the job list. With `api_key` set, add `-H "X-API-Key: $KEY"`.

`reload` reads the process ID of the daemon from `~/.config/sshfs-keeper/daemon.pid`.
[Architecture](architecture.md#reload) lists what a reload applies.

## Global options

Write them before the subcommand.

| Option | Effect |
| :--- | :--- |
| `-c PATH` | Configuration file, for `start`. |
| `--port N` | Port of the daemon. The client default is 8765, whatever the file says. |
| `--api-key KEY` | The `api_key` of the daemon, when its file sets one. `status`, `syncs`, `mount` and `unmount` send it. |

The client connects to `http://127.0.0.1`. It does not work with a daemon that uses TLS.

---
[← Prev](configuration.md) · [Home](index.md) · [Next →](api.md)
