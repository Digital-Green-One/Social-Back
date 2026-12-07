from django.contrib import admin

from .models import Block, Friendship, FriendRequest

admin.site.register(Friendship)
admin.site.register(FriendRequest)
admin.site.register(Block)
