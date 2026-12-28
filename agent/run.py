"""Run the agent on an idea. Usage: python3 run.py "a 5 V to 3.3 V board with one LED"."""
import sys

from kicad_agent.agent import agent_loop

if __name__ == "__main__":
    from kicad_agent import progress   # plan-fix v1.9: the dashboard shows every decision, not only the model's tool calls
    progress.show_all()
    if len(sys.argv) < 2:
        sys.exit('usage: python3 run.py "your idea"')
    print(agent_loop(" ".join(sys.argv[1:])))
