from .models import Membership


def approved_group_ids(user):
    return Membership.objects.filter(user=user, status=Membership.APPROVED).values_list('group_id', flat=True)


def get_membership(user, group):
    return Membership.objects.filter(group=group, user=user).first()


def is_approved_member(user, group):
    m = get_membership(user, group)
    return bool(m and m.status == Membership.APPROVED)


def is_group_staff(user, group):
    m = get_membership(user, group)
    return bool(m and m.is_staff)
