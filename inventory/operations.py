"""The only public write entry point; transaction and audit details stay private."""
from inventory._operations_impl import apply

__all__ = ['apply']
